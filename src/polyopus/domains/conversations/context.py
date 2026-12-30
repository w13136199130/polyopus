"""Turn context assembly (docs/28 MEM-001).

The engine used to send only the newest user message. This module is the
single place that decides what the model actually sees:

1. the pinned expert's system prompt (stable prefix, cache-friendly),
2. recalled memory (volatile),
3. knowledge-base evidence (volatile),
4. recent conversation history ending with the current user message.

When the estimate exceeds the model input budget, trimming follows MEM-001:
knowledge evidence first, then the oldest conversation messages, then memory.
The newest user message is always retained (truncated only as a last resort).

`estimate_tokens` is deliberately a cheap character heuristic, not a real
tokenizer: it is used for a budget guard rail, not billing.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from polyopus.domains.agents import persona as mbti_persona
from polyopus.domains.agents import workspace as agent_workspace
from polyopus.domains.conversations import context_state, token_budget
from polyopus.domains.security import ai_guard
from polyopus.domains.skills import service as skill_service
from polyopus.kernel.models.gateway import ChatMessage, VisionImage

DEFAULT_HISTORY_LIMIT = 60
MIN_KEEP_MESSAGES = 2
OUTPUT_RESERVE_TOKENS = 2_048
SUMMARY_PREFIX = "历史对话摘要（较早消息已压缩）：\n"
SKILLS_PREFIX = "## Skills"
MEMORY_MARKER = "已知记忆（供参考）："


def estimate_tokens(text: str, *, calibration: float = 1.0) -> int:
    """Mixed Chinese/JSON/Latin token estimate (LV2-03 token_budget)."""
    return token_budget.estimate_text_tokens(text, calibration=calibration)


@dataclass(frozen=True)
class AgentContext:
    system_prompt: str = ""
    model: str | None = None
    name: str | None = None
    # The composed prompt split into its stable base and its skills section so
    # assemble() can budget and report the skills schema separately.
    base_prompt: str = ""
    skills_prompt: str = ""
    # Materialised skill ids from the pinned/draft files (CAP-03 shadow).
    skills: tuple[str, ...] = ()
    # D-06 transition switch: "index" (default) or legacy "full".
    skill_prompt_mode: str = "index"


PROMPT_FILES = ("SOUL.md", "IDENTITY.md", "AGENTS.md", "TOOLS.md")
MAX_FILE_PROMPT_CHARS = 32_000

MBTI_LABELS = {
    code: profile.name for code, profile in mbti_persona.PROFILES.items()
}


def _mbti_block(value: str, *, subject: str) -> str:
    return mbti_persona.render_mbti_prompt(value, subject=subject)


def _personality_block(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    owner_id: str | None,
    agent_mbti: str = "",
) -> str:
    if agent_mbti in MBTI_LABELS:
        return _mbti_block(agent_mbti, subject="专家人格偏好")
    if not owner_id:
        return ""
    row = conn.execute(
        "SELECT preferences_json FROM users WHERE tenant_id = ? AND user_id = ?",
        (tenant_id, owner_id),
    ).fetchone()
    if row is None:
        return ""
    try:
        prefs = json.loads(str(row["preferences_json"] or "{}"))
    except ValueError:
        return ""
    value = prefs.get("mbti") if isinstance(prefs, dict) else None
    if value not in MBTI_LABELS:
        return ""
    return _mbti_block(str(value), subject="用户偏好")


def _compose_prompt_parts(
    base: str, files: dict[str, str],
    allowed_skills: set[str] | None = None,
    disabled_skills: set[str] | None = None,
    prompt_mode: str = "index",
) -> tuple[str, str]:
    """Legacy systemPrompt, expert config files, then skills.

    Default (``index``) keeps progressive disclosure: only name, description
    and when_to_use enter the stable prompt; full bodies are fetched on demand
    via ``skill.read(slug)``. ``full`` is the D-06 compatibility switch that
    restores complete SKILL.md bodies for one rollout."""
    parts = [base.strip()] if base.strip() else []
    for name in PROMPT_FILES:
        content = str(files.get(name) or "").strip()
        if content:
            parts.append(f"## {name}\n\n{content}")

    slugs = {
        key.split("/")[1]
        for key in files
        if key.startswith("skills/") and key.count("/") >= 1
    }
    index_lines: list[str] = []
    full_sections: list[str] = []
    for slug in sorted(slugs):
        if allowed_skills is not None and slug not in allowed_skills:
            continue
        if disabled_skills is not None and slug in disabled_skills:
            continue
        manifest: dict[str, object] = {}
        raw = files.get(f"skills/{slug}/manifest.json")
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    manifest = parsed
            except ValueError:
                manifest = {}
        if manifest.get("enabled") is False:
            continue
        body = str(files.get(f"skills/{slug}/SKILL.md") or "")
        if not body.strip() and not manifest:
            continue
        name = str(manifest.get("name") or slug).strip() or slug
        description = " ".join(str(manifest.get("description") or "").split())
        when = " ".join(str(manifest.get("when_to_use") or "").split())
        if not when:
            when = skill_service.extract_when_to_use({}, body)
        if prompt_mode == "full":
            section = f"### {name}（slug: {slug}）"
            if description:
                section += f"\n\n{description[:300]}"
            if when:
                section += f"\n\n什么时候用：{when[:300]}"
            content = body.strip()
            if content:
                section += f"\n\n{content}"
            full_sections.append(section)
            continue
        line = f"- {name}（slug: {slug}）"
        if description:
            line += f"：{description[:300]}"
        if when:
            line += f"｜什么时候用：{when[:300]}"
        index_lines.append(line)
    if full_sections:
        skills = "## Skills\n\n" + "\n\n".join(full_sections)
    elif index_lines:
        skills = (
            "## Skills\n\n"
            "技能正文未加载；需要时调用 `skill.read` 工具，参数 `slug` 从下列"
            "索引选择。索引包含 name / description / when_to_use：\n\n"
            + "\n".join(index_lines)
        )
    else:
        skills = ""
    return "\n\n".join(parts), skills


def _compose_prompt(
    base: str, files: dict[str, str],
    allowed_skills: set[str] | None = None,
    disabled_skills: set[str] | None = None,
    prompt_mode: str = "index",
) -> str:
    prefix, skills = _compose_prompt_parts(
        base, files, allowed_skills, disabled_skills, prompt_mode,
    )
    return "\n\n".join(part for part in (prefix, skills) if part)[
        :MAX_FILE_PROMPT_CHARS
    ]


def _draft_files(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None = None,
) -> dict[str, str]:
    if workspace_root is not None:
        on_disk = agent_workspace.read_draft_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        )
        if on_disk is not None:
            return on_disk
    rows = conn.execute(
        "SELECT name, content FROM agent_files WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    ).fetchall()
    return {str(row["name"]): str(row["content"]) for row in rows}


def thread_skill_files(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
    workspace_root: Path | None = None,
    version_id: str | None = None,
) -> dict[str, str]:
    """The same pinned file snapshot `agent_context` builds (for skill.read)."""
    row = conn.execute(
        "SELECT agent_id, agent_version_id FROM threads"
        " WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None or not row["agent_id"]:
        return {}
    agent_id = str(row["agent_id"])
    effective_version = (
        version_id if version_id is not None else row["agent_version_id"]
    )
    version = conn.execute(
        """
        SELECT files_json, version FROM agent_versions
        WHERE tenant_id = ? AND agent_id = ?
          AND (CAST(? AS TEXT) IS NULL OR CAST(id AS TEXT) = CAST(? AS TEXT))
        ORDER BY is_current DESC, version DESC LIMIT 1
        """,
        (tenant_id, agent_id, effective_version, effective_version),
    ).fetchone()
    files: dict[str, str] = {}
    version_no = 0
    if version is not None:
        version_no = int(version["version"] or 0)
        if version["files_json"]:
            try:
                parsed_files = json.loads(str(version["files_json"]))
            except ValueError:
                parsed_files = {}
            if isinstance(parsed_files, dict):
                files = {str(key): str(value) for key, value in parsed_files.items()}
    if version_no == 0:
        files = _draft_files(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        )
        if workspace_root is not None:
            files.update(skill_service.binding_files(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                workspace_root=workspace_root,
            ))
    elif workspace_root is not None:
        on_disk = agent_workspace.read_version_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            version=version_no,
        )
        if on_disk:
            files = on_disk
    return files


def agent_context(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
    workspace_root: Path | None = None,
    allowed_skills: set[str] | None = None,
    prompt_mode: str | None = None,
    version_id: str | None = None,
) -> AgentContext:
    """The expert config pinned at thread creation (never the live draft).

    D-12: callers processing a turn pass ``version_id=turns.agent_version_id``
    so a thread upgrade cannot change an already-started turn.
    """
    row = conn.execute(
        """
        SELECT t.agent_id, t.agent_version_id, t.owner_id, a.name
        FROM threads t
        LEFT JOIN agents a ON a.agent_id = t.agent_id AND a.tenant_id = t.tenant_id
        WHERE t.tenant_id = ? AND t.thread_id = ?
        """,
        (tenant_id, thread_id),
    ).fetchone()
    if row is None or not row["agent_id"]:
        return AgentContext()
    agent_id = str(row["agent_id"])
    effective_version = (
        version_id if version_id is not None else row["agent_version_id"]
    )
    version = conn.execute(
        """
        SELECT config_json, files_json, version FROM agent_versions
        WHERE tenant_id = ? AND agent_id = ?
          AND (CAST(? AS TEXT) IS NULL OR CAST(id AS TEXT) = CAST(? AS TEXT))
        ORDER BY is_current DESC, version DESC LIMIT 1
        """,
        (tenant_id, agent_id, effective_version, effective_version),
    ).fetchone()
    config: dict[str, object] = {}
    files: dict[str, str] = {}
    version_no = 0
    if version is not None:
        version_no = int(version["version"] or 0)
        if version["config_json"]:
            try:
                parsed = json.loads(str(version["config_json"]))
            except ValueError:
                parsed = {}
            if isinstance(parsed, dict):
                config = parsed
        if version["files_json"]:
            try:
                parsed_files = json.loads(str(version["files_json"]))
            except ValueError:
                parsed_files = {}
            if isinstance(parsed_files, dict):
                files = {str(key): str(value) for key, value in parsed_files.items()}

    # Draft threads (version 0) read the live expert files; published threads
    # read the immutable version snapshot (workspace dir, DB fallback).
    if version_no == 0:
        files = _draft_files(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        )
        if workspace_root is not None:
            files.update(skill_service.binding_files(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                workspace_root=workspace_root,
            ))
    elif workspace_root is not None:
        on_disk = agent_workspace.read_version_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            version=version_no,
        )
        if on_disk:
            files = on_disk

    base_prompt = str(config.get("systemPrompt") or "")
    disabled = (
        skill_service.disabled_skills(workspace_root, tenant_id)
        if workspace_root is not None else set()
    )
    mode = (prompt_mode or "").strip().lower()
    if mode not in ("index", "full"):
        from polyopus.config import load_settings

        mode = load_settings().skill_prompt_mode
    prefix, skills_block = _compose_prompt_parts(
        base_prompt, files, allowed_skills, disabled, mode,
    )
    personality = _personality_block(
        conn, tenant_id=tenant_id, owner_id=str(row["owner_id"] or "") or None,
        agent_mbti=str(config.get("mbti") or ""),
    )
    if personality:
        prompt = f"{prefix}\n\n{personality}" if prefix else personality
    else:
        prompt = prefix
    prompt = prompt[:MAX_FILE_PROMPT_CHARS]
    base_text = prompt
    remaining = MAX_FILE_PROMPT_CHARS - len(prompt) - 2
    skills_prompt = skills_block[:remaining] if skills_block and remaining > 0 else ""
    if skills_prompt:
        prompt = f"{prompt}\n\n{skills_prompt}" if prompt else skills_prompt
    skills = tuple(sorted({
        parts[1]
        for key in files
        if (parts := key.split("/")) and len(parts) >= 3 and parts[0] == "skills"
        and (allowed_skills is None or parts[1] in allowed_skills)
        and parts[1] not in disabled
    }))
    return AgentContext(
        system_prompt=prompt,
        model=str(config.get("model") or "").strip() or None,
        name=str(row["name"]) if row["name"] else None,
        base_prompt=base_text,
        skills_prompt=skills_prompt,
        skills=skills,
        skill_prompt_mode=mode,
    )


def message_history(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    limit: int = DEFAULT_HISTORY_LIMIT,
    data_dir: Path | None = None,
    vision_max_images: int = 0,
    vision_max_image_bytes: int = 4_000_000,
    include_state_context: bool = True,
) -> list[ChatMessage]:
    """Completed user/assistant rows, oldest first.

    P1-07: tool rows are never replayed as ``role=tool`` without their
    originating assistant call, but durable bounded tool evidence and the
    current plan/constraint summary are injected as one trust-labelled system
    block. Compacted snapshots hide only the summarized prefix; retained
    recent messages stay. Evidence/plan blocks have their own token budget and
    explicit omission markers.

    O-20: when ``vision_max_images > 0`` (vision-capable model), user messages
    attach up to that many <=2048px display images (newest messages first);
    omitted images get a text note in the message content."""
    through_seq = 0
    try:
        snapshot = context_state.latest_snapshot(
            conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
        )
    except sqlite3.Error:
        snapshot = None
    if snapshot is not None:
        through_seq = int(snapshot.get("throughSeq") or 0)
    rows = conn.execute(
        """
        SELECT role, content, content_json FROM messages
        WHERE tenant_id = ? AND thread_id = ? AND deleted_at IS NULL
          AND status = 'completed' AND role IN ('user', 'assistant')
          AND (content <> '' OR content_json IS NOT NULL AND content_json <> '')
          AND seq > ?
        ORDER BY seq DESC LIMIT ?
        """,
        (tenant_id, thread_id, through_seq, max(2, min(limit, 200))),
    ).fetchall()
    from polyopus.domains.conversations import attachments as attachments_svc

    remaining = max(0, int(vision_max_images))
    built: list[ChatMessage] = []
    for row in rows:
        role: Literal["system", "user", "assistant", "tool"] = (
            "assistant" if str(row["role"]) == "assistant" else "user"
        )
        content = attachments_svc.render_content(
            str(row["content"]), row["content_json"],
        )
        images: list[VisionImage] = []
        if (
            role == "user"
            and remaining > 0
            and data_dir is not None
            and row["content_json"]
        ):
            selected, notes = attachments_svc.vision_images(
                conn, row["content_json"], data_dir=data_dir,
                max_images=remaining,
                max_image_bytes=max(1, int(vision_max_image_bytes)),
            )
            if notes:
                content = (
                    f"{content}\n\n" + "\n".join(notes)
                    if content.strip() else "\n".join(notes)
                )
            images = [
                VisionImage(
                    mime=item["mime"], data_url=item["dataUrl"],
                    name=item["name"], attachment_id=item["attachmentId"],
                )
                for item in selected
            ]
            remaining -= len(images)
        built.append(ChatMessage(
            role=role, content=content, images=tuple(images),
        ))
    history = list(reversed(built))
    if include_state_context:
        try:
            from polyopus.domains.conversations import history_context

            state_block, _meta = history_context.build_state_context(
                conn, tenant_id=tenant_id, thread_id=thread_id,
            )
        except sqlite3.Error:
            state_block = None
        if state_block:
            state_message = ChatMessage(role="system", content=state_block)
            # The newest user row is the question being answered. Put the
            # reconstructed state immediately before it so it survives the
            # front-trimming order in assemble() longer than old prose.
            if history and history[-1].role == "user":
                history.insert(len(history) - 1, state_message)
            else:
                history.append(state_message)
    return history


@dataclass(frozen=True)
class ContextStats:
    budget_tokens: int
    estimated_tokens: int
    history_messages: int
    dropped_history: int = 0
    dropped_knowledge: bool = False
    dropped_memory: bool = False
    truncated: bool = False
    system_tokens: int = 0
    tools_tokens: int = 0
    skills_tokens: int = 0
    memory_tokens: int = 0
    knowledge_tokens: int = 0
    summary_tokens: int = 0
    recent_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    extra_tokens: int = 0
    wire_input_tokens: int = 0
    dropped_images: int = 0
    breakdown: tuple[tuple[str, int], ...] = ()


def _tokens(
    messages: list[ChatMessage], *, calibration: float = 1.0,
) -> int:
    return token_budget.estimate_messages_tokens(
        messages, calibration=calibration,
    )


def assemble(
    *,
    system_prompt: str,
    agent_name: str | None,
    memory: str,
    knowledge: str,
    history: list[ChatMessage],
    current_user_content: str,
    max_input_tokens: int,
    output_reserve: int = OUTPUT_RESERVE_TOKENS,
    summary: str = "",
    skills_prompt: str = "",
    tools_tokens: int = 0,
    skills_tokens: int = 0,
    extra_tokens: int = 0,
    calibration: float = 1.0,
) -> tuple[list[ChatMessage], ContextStats]:
    """Build the model message list under a token budget.

    Stable order: pinned system prompt first, then summary/knowledge system
    blocks, then history; recalled memory is appended to the current user
    message tail so the system prefix stays cache-friendly. Trimming order is
    MEM-001: knowledge first, then oldest history, then memory.
    `history` should already be oldest-first and include the current user
    message; if it does not (projection lag), it is appended here."""
    budget = max(512, max_input_tokens - output_reserve)
    prompt = system_prompt.strip()
    if not prompt and agent_name:
        prompt = f"你是{agent_name}。"
    # A runaway prompt must not crowd out the conversation.
    if estimate_tokens(prompt, calibration=calibration) > budget // 2:
        prompt = prompt[: max(200, budget)]

    hist = list(history)
    if (
        not hist
        or hist[-1].role != "user"
        or hist[-1].content.strip() != current_user_content.strip()
    ):
        hist.append(ChatMessage(role="user", content=current_user_content))

    memory_block = memory.strip()
    knowledge_block = knowledge.strip()
    summary_block = summary.strip()
    skills_block = skills_prompt.strip()
    skills_in_messages = bool(skills_block)
    external_schema_tokens = (
        max(0, int(tools_tokens)) + max(0, int(extra_tokens))
        + (0 if skills_in_messages else max(0, int(skills_tokens)))
    )
    dropped_knowledge = False
    dropped_memory = False
    dropped_history = 0
    dropped_images = 0
    truncated = False

    def build() -> list[ChatMessage]:
        messages: list[ChatMessage] = []
        if prompt:
            messages.append(ChatMessage(role="system", content=prompt))
        if skills_block:
            messages.append(ChatMessage(role="system", content=skills_block))
        if summary_block:
            messages.append(ChatMessage(
                role="system",
                content=f"{SUMMARY_PREFIX}{summary_block}",
            ))
        if hist:
            messages.extend(hist[:-1])
            if knowledge_block:
                messages.append(ChatMessage(
                    role="user",
                    content=ai_guard.wrap_untrusted_tool_output(
                        knowledge_block, tool_key="knowledge",
                        source="knowledge",
                    ),
                ))
            if memory_block:
                messages.append(ChatMessage(
                    role="user",
                    content=ai_guard.wrap_untrusted_tool_output(
                        memory_block, tool_key="memory", source="memory",
                    ),
                ))
            messages.append(hist[-1])
        else:
            messages.extend(hist)
        return messages

    def over() -> bool:
        return (
            _tokens(build(), calibration=calibration) + external_schema_tokens
            > budget
        )

    if over() and knowledge_block:
        knowledge_block = ""
        dropped_knowledge = True
    while over() and len(hist) > MIN_KEEP_MESSAGES:
        hist.pop(0)
        dropped_history += 1
    if over() and memory_block:
        memory_block = ""
        dropped_memory = True

    # Images are charged per message. Once text-only trimming cannot make
    # room, drop attachments from the oldest message first and record it.
    while over():
        image_index = next(
            (index for index, message in enumerate(hist)
             if getattr(message, "images", ())),
            None,
        )
        if image_index is None:
            break
        image_message = hist[image_index]
        dropped_images += len(image_message.images)
        hist[image_index] = replace(image_message, images=())

    # Still over: trim the oldest remaining messages from the front, then the
    # newest user message's tail as the very last resort.
    message_budget = budget - external_schema_tokens
    while over() and len(hist) > 1:
        current = _tokens(build(), calibration=calibration)
        first = hist[0]
        cut = max(1, (current - message_budget) * 2)
        if len(first.content) <= cut:
            hist.pop(0)
            dropped_history += 1
        else:
            hist[0] = ChatMessage(
                role=first.role,
                content=first.content[: max(1, len(first.content) - cut)],
                images=first.images,
            )
            truncated = True
    if over() and hist:
        last = hist[-1]
        keep = max(
            64,
            len(last.content)
            - (_tokens(build(), calibration=calibration) - message_budget) * 2,
        )
        hist[-1] = ChatMessage(
            role=last.role, content=last.content[:keep], images=last.images,
        )
        truncated = True

    # The stable system prompt is the last text component that can shrink
    # when tool/skill schemas alone are close to the budget.
    while over() and prompt:
        current = _tokens(build(), calibration=calibration) + external_schema_tokens
        excess = max(1, current - budget)
        new_length = max(200, len(prompt) - excess * 2)
        if new_length >= len(prompt):
            new_length = len(prompt) - max(1, len(prompt) // 10)
        prompt = prompt[:new_length]
        truncated = True

    messages = build()
    estimated = _tokens(messages, calibration=calibration)
    system_tokens = estimate_tokens(prompt, calibration=calibration)
    summary_tokens = estimate_tokens(
        f"{SUMMARY_PREFIX}{summary_block}" if summary_block else "",
        calibration=calibration,
    )
    skills_tokens_final = (
        estimate_tokens(skills_block, calibration=calibration)
        if skills_block else max(0, int(skills_tokens))
    )
    knowledge_tokens = estimate_tokens(
        ai_guard.wrap_untrusted_tool_output(
            knowledge_block, tool_key="knowledge", source="knowledge",
        ) if knowledge_block else "",
        calibration=calibration,
    )
    memory_tokens = estimate_tokens(
        ai_guard.wrap_untrusted_tool_output(
            memory_block, tool_key="memory", source="memory",
        ) if memory_block else "",
        calibration=calibration,
    )
    recent_tokens = token_budget.estimate_messages_tokens(
        hist, calibration=calibration,
    )
    breakdown = (
        ("system", system_tokens),
        ("tools", max(0, int(tools_tokens))),
        ("skills", skills_tokens_final),
        ("memory", memory_tokens),
        ("knowledge", knowledge_tokens),
        ("summary", summary_tokens),
        ("recent", recent_tokens),
        ("output", max(0, int(output_reserve))),
    )
    return messages, ContextStats(
        budget_tokens=budget,
        estimated_tokens=estimated,
        history_messages=len(hist),
        dropped_history=dropped_history,
        dropped_knowledge=dropped_knowledge,
        dropped_memory=dropped_memory,
        truncated=truncated,
        system_tokens=system_tokens,
        tools_tokens=max(0, int(tools_tokens)),
        skills_tokens=skills_tokens_final,
        memory_tokens=memory_tokens,
        knowledge_tokens=knowledge_tokens,
        summary_tokens=summary_tokens,
        recent_tokens=recent_tokens,
        input_tokens=estimated,
        output_tokens=max(0, int(output_reserve)),
        extra_tokens=max(0, int(extra_tokens)),
        wire_input_tokens=(
            estimated + max(0, int(tools_tokens))
            + max(0, int(extra_tokens))
            + (0 if skills_in_messages else max(0, int(skills_tokens)))
        ),
        dropped_images=dropped_images,
        breakdown=breakdown,
    )


__all__ = [
    "AgentContext",
    "ContextStats",
    "assemble",
    "agent_context",
    "estimate_tokens",
    "message_history",
]
