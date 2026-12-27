"""Read the existing demo site's separately mounted city data."""

import os
from dataclasses import dataclass
from pathlib import Path

LAYERS = ("roads", "buildings", "water", "green", "places")
SITES = {False: "fleet.dexuai.com", True: "fleet.fuyera.com"}


@dataclass(frozen=True)
class SiteData:
    root: Path
    english: bool

    @property
    def graph(self) -> Path:
        return self.root / "graph.json"

    def layer(self, filename: str) -> Path | None:
        prefix = "sg-" if self.english else ""
        for name in LAYERS:
            if filename == f"{prefix}{name}.json":
                return self.root / "city" / f"{name}.json"
        return None


def load_site_data(host: str | None, *, english: bool, demo: bool) -> SiteData | None:
    """Opt in only for the two existing, language-matched read-only demo sites."""
    setting = os.environ.get("VIOT_SITE_DATA")
    if setting is None:
        return None
    if not demo or host != SITES[english]:
        raise ValueError("VIOT_SITE_DATA requires the existing demo hostname and matching language")
    root = Path(setting)
    if not setting or not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ValueError("VIOT_SITE_DATA requires an absolute directory without symbolic links")
    files = [root / "graph.json", *(root / "city" / f"{name}.json" for name in LAYERS)]
    for path in files:
        if path.resolve() != path or not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"VIOT_SITE_DATA is missing a regular data file: {path.relative_to(root)}")
        with path.open("rb") as stream:
            stream.read(1)
    return SiteData(root, english)
