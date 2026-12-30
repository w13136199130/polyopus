"""Business domains.

P1-10: importing any domain registers the built-in vertical capability packs
and their generic kernel tool metadata.  The kernel itself stays vertical-free.
"""

from polyopus.domains.reports import pack as _report_pack

_report_pack.register()

__all__: list[str] = []
