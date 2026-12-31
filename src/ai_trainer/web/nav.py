"""The signed-in shell's sections (ADR-0019, tickets #40 and #41): one list in code, so
`layouts/app.html` never branches on the current route by hand. A section appears here only
once its page exists; M0 ships Chat, Settings and, for admins, Admin (ADR-0005 — admin rights
are derived per request), History joins between Chat and Settings (#515), and Stats joins
between History and Settings (#744)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class NavSection:
    id: str
    label: str
    href: str
    icon: str
    admin_only: bool = False
    # Paths under these prefixes belong to the section too (the chat's `/c/…`, ADR-0021).
    prefixes: tuple[str, ...] = ()

    def is_current(self, path: str) -> bool:
        return path == self.href or path.startswith(self.prefixes)


NAV_SECTIONS: tuple[NavSection, ...] = (
    NavSection(id="chat", label="Chat", href="/", icon="message-circle", prefixes=("/c/",)),
    NavSection(
        id="plans",
        label="Plans",
        href="/plans",
        icon="calendar-check",
        prefixes=("/plans/",),
    ),
    NavSection(
        id="history", label="History", href="/history", icon="history", prefixes=("/history/",)
    ),
    NavSection(
        id="stats",
        label="Stats",
        href="/stats",
        icon="chart-no-axes-column",
        prefixes=("/stats/",),
    ),
    NavSection(id="settings", label="Settings", href="/settings", icon="settings"),
    NavSection(
        id="admin",
        label="Admin",
        href="/admin",
        icon="shield-check",
        admin_only=True,
        prefixes=("/admin/",),
    ),
)


def visible_sections(*, is_admin: bool) -> tuple[NavSection, ...]:
    return tuple(section for section in NAV_SECTIONS if not section.admin_only or is_admin)
