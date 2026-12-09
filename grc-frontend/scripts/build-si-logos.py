"""Build public/logos/si/ from an unpacked simple-icons npm package (CC0).

    npm pack simple-icons@16.40.0 && tar -xzf simple-icons-16.40.0.tgz
    python scripts/build-si-logos.py package public/logos/si

Writes every icon as <slug>.svg with its brand colour filled in (same form as the hand-picked marks in
public/logos/), and index.json: normalised title/alias -> slug, for src/components/ui/brandLogos.ts siLogoFile.
`norm` here must stay equal to brandLogos.ts productKey: the index keys and the lookups are built by the two.
"""
import json
import os
import re
import sys

# Titles that are ordinary words in program names: as a key they would put a brand on the wrong program.
STOP = {
    "update", "security", "tools", "tool", "runtime", "driver", "drivers", "service", "services", "host", "client",
    "server", "web", "app", "apps", "manager", "support", "launcher", "studio", "player", "office", "components",
    "plugin", "plugins", "helper", "agent", "core", "sdk", "framework", "library", "redistributable", "package",
    "edition", "setup", "installer", "system", "systems", "windows", "microsoft", "media", "audio", "video", "graphics",
    "network", "connect", "cloud", "data", "files", "file", "local", "remote", "desktop", "mobile", "device", "devices",
    "camera", "print", "printer", "scanner", "search", "mail", "chat", "phone", "music", "photo", "photos", "maps",
    "notes", "news", "store", "shop", "wallet", "pay", "go", "lens", "dash", "box", "bit", "one", "hub", "base", "fire",
    "edge", "spring", "ring", "ray", "wave", "flow", "stack", "line", "link", "mint", "arc", "kit", "pro", "max", "plus",
    "home", "live", "run", "code", "open", "free", "basic", "simple", "quick", "smart", "easy", "fast", "power", "net",
    "vision", "visual", "express", "insights", "monitor", "make", "build", "test", "tests", "help", "health", "eve",
    "web components", "everything", "meld", "typing",
}


def norm(s: str) -> str:
    s = re.sub(r"\(.*?\)", " ", s.lower())
    s = re.sub(r"\b(v?\d[\w.]*|x64|x86|amd64|arm64|64-bit|32-bit|64 bit|32 bit)\b", " ", s, flags=re.ASCII)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#]+", " ", s)).strip()


def build(pkg: str) -> tuple[list, dict]:
    data = json.load(open(os.path.join(pkg, "data", "simple-icons.json"), encoding="utf-8"))
    icons = data if isinstance(data, list) else data["icons"]
    index: dict = {}
    for icon in icons:
        for title in [icon["title"]] + list((icon.get("aliases") or {}).get("aka") or []):
            key = norm(title)
            if len(key) >= 3 and key not in STOP:
                index.setdefault(key, icon["slug"])
    return icons, index


def main() -> None:
    pkg, out = sys.argv[1], sys.argv[2]
    icons, index = build(pkg)
    os.makedirs(out, exist_ok=True)
    for icon in icons:
        svg = open(os.path.join(pkg, "icons", f"{icon['slug']}.svg"), encoding="utf-8").read()
        assert svg.startswith("<svg ") and "<script" not in svg, icon["slug"]
        with open(os.path.join(out, f"{icon['slug']}.svg"), "w", encoding="utf-8", newline="\n") as f:
            f.write(svg.replace("<svg ", f'<svg fill="#{icon["hex"]}" ', 1))
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(index, f, separators=(",", ":"), sort_keys=True)
    print(f"{len(icons)} icons, {len(index)} index keys -> {out}")


if __name__ == "__main__":
    main()
