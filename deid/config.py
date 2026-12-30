"""Local app settings (git-ignored JSON).

Minimal for now - the active project name, the receiver AE/port, and the
bug-report address. Real destinations and credentials are added in later phases
and, like everything here, live only in the local ``De-ID-data`` folder.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict

from . import paths
from .model import Node


@dataclass
class Settings:
    my_aetitle: str = "DEID"
    bug_report_email: str = ""
    receiver_aetitle: str = "DEID_SCP"
    receiver_port: int = 11112
    # Bind loopback by default so the inbox is not reachable from other machines
    # (set "0.0.0.0" to listen on all interfaces). ``receiver_allowed_aets``
    # restricts which calling AE titles may associate; empty accepts any peer.
    receiver_bind_host: str = "127.0.0.1"
    receiver_allowed_aets: list = field(default_factory=list)
    # Q/R De-ID from an archive set to C-MOVE: the same AE title / port
    # listen only while such a run is going, and only accept the studies it
    # asked for. The archive is another machine, so all interfaces.
    move_bind_host: str = "0.0.0.0"
    active_project: str = ""
    # GUI state.
    appearance: str = "System"          # System | Light | Dark
    ui_scale: float = 1.15
    ui_scale_auto: bool = True          # text size follows the window
    window_geometry: str = ""
    window_maximized: bool = False
    last_view: str = "projects"
    # Nav-rail groups the user collapsed (by group label, e.g. "CONFIG").
    nav_collapsed: list = field(default_factory=list)
    # Pane sizes / minimized panes per screen (gui/panes.py).
    panes: dict = field(default_factory=dict)
    # PHI Scan (headers): tags the user marked fine, e.g. "(0008,1030)".
    phiscan_skip_tags: list = field(default_factory=list)
    phiscan_skip_uids: bool = False
    # Viewer: what a drop does when it holds several studies - "pick" lists
    # them to choose from, "open" opens them all at once. One study always
    # opens straight away.
    viewer_on_drop: str = "pick"
    # Remembered picker selections, keyed by picker name (filled in later).
    last_destinations: dict = field(default_factory=dict)
    # De-ID a Copy: "Then send to" the chosen destination after a run.
    deid_send: bool = False

    @classmethod
    def load(cls) -> "Settings":
        p = paths.config_path()
        if p.exists():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                s = cls()
                for k in cls.__dataclass_fields__:
                    if k in d:
                        setattr(s, k, d[k])
                # Saved before Auto existed: a size someone chose stays.
                if ("ui_scale_auto" not in d
                        and d.get("ui_scale", 1.15) != 1.15):
                    s.ui_scale_auto = False
                return s
            except (json.JSONDecodeError, OSError, TypeError, ValueError):
                pass
        return cls()

    def save(self) -> None:
        paths.config_path().write_text(
            json.dumps(asdict(self), indent=2), encoding="utf-8")


def load_destinations() -> list[Node]:
    """Export destinations (research PACS/VNA). Local, git-ignored."""
    p = paths.destinations_path()
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            return [Node.from_dict(d) for d in raw]
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            pass
    return []


def save_destinations(nodes: list[Node]) -> None:
    paths.destinations_path().write_text(
        json.dumps([n.to_dict() for n in nodes], indent=2), encoding="utf-8")
