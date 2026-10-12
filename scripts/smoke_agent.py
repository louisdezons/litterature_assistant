"""One real reading-agent call on a synthetic page (Codex or OpenCode per config); no account access or vault writes."""
from pathlib import Path
import sys
import tempfile

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from litterature_assistant.agent import make_agent, MAP_SCHEMA
from litterature_assistant.core import load_config

root = Path(__file__).resolve().parents[1]
cfg = load_config(root / "config.toml")
cfg["agent"]["timeout_seconds"] = 180
with tempfile.TemporaryDirectory(prefix="litterature-smoke-") as folder:
    cfg["data_dir"] = Path(folder)
    image = Path(folder) / "synthetic.png"
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=350)
        page.insert_text((35, 40), "SYNTHETIC TEST PAGE - NOT A RESEARCH PAPER", fontsize=16)
        page.insert_text((35, 80), "Navigation toy example: two sensors measure the same scalar.", fontsize=12)
        page.insert_text((35, 110), "Their arithmetic mean is x = (a + b) / 2. No empirical result is claimed.", fontsize=12)
        page.insert_text((35, 140), "For a = 2 and b = 4, x = 3. Equation (1).", fontsize=12)
        page.draw_rect(pymupdf.Rect(35, 180, 260, 260), color=(0, 0, 1))
        page.insert_text((45, 220), "Figure 1: schematic test box", fontsize=12)
        page.get_pixmap(dpi=120).save(image)
    answer = make_agent(cfg).ask(
        "Read the attached synthetic page, physical page 1. Return pages_read=[1], evidence describing the toy example, "
        "and visuals=[] (no crops required for this smoke test). Explicitly call it synthetic.", MAP_SCHEMA, [image])
    assert answer["pages_read"] == [1]
    assert "synthetic" in answer["evidence"].lower()
    print(f"PASS: the {cfg['agent'].get('backend', 'codex')} reading backend authenticated, "
          "read an attached page image and returned valid structured JSON.")

