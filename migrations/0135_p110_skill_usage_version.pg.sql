-- P1-10: audit which skill version supplied each turn's skill.read body.
ALTER TABLE skill_usage ADD COLUMN skill_version TEXT NOT NULL DEFAULT '';
