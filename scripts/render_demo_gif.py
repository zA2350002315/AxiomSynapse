"""Render a 45-second workflow animation from a real offline demo report."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 1120, 630
NAVY, BLUE, GREEN, MUTED, WHITE = "#101827", "#4f8cff", "#50d890", "#a9b7ca", "#f4f7fb"


def demo_cards(report: dict) -> list[tuple[str, list[str], str, int]]:
    result = next((item for item in report.get("results", []) if item.get("id") == "line-count"), None)
    if result is None:
        raise ValueError("report must contain the line-count demo case")
    runs = {run["stage"]: run for run in result.get("runs", [])}
    first, reuse, changed = (runs.get(stage, {}) for stage in ("first", "reuse", "changed-input"))
    is_passed = lambda run: run.get("passed") is True
    reuse_status = (reuse.get("program") or {}).get("status", "missing")
    changed_status = (changed.get("program") or {}).get("status", "missing")
    cards = [
        ("AxiomSynapse", ["Compile verified agent runs into reusable workflows.",
                          "Offline workflow walkthrough"], BLUE, 5000),
        ("1 / 4   First run", ["Task: count non-empty lines in input.txt",
                               f"Agent execution: {'PASSED' if is_passed(first) else 'FAILED'}",
                               f"Steps: {first.get('steps', 0)}"], BLUE, 8000),
        ("2 / 4   Verify and save", ["Check the generated report against the expected result.",
                                     f"Program saved: {'YES' if result.get('program_id') else 'NO'}"], GREEN, 8000),
        ("3 / 4   Reuse", [f"Same task: {'PASSED' if is_passed(reuse) else 'FAILED'}",
                           f"Program status: {reuse_status}", "The verified tool sequence runs again."], GREEN, 8000),
        ("4 / 4   Input changed", [f"Changed input: {'PASSED' if is_passed(changed) else 'FAILED'}",
                                   f"Old program: {changed_status}",
                                   "The task returns to the Agent flow."], BLUE, 8000),
        ("Verified workflow, limited claim", [
            f"Checkpoint recovery: {'PASSED' if result.get('recovery_ok') else 'FAILED'}",
            "Scripted model; this does not measure live-model quality or speed.",
            "Run: python scripts/run_golden.py --demo"], MUTED, 8000),
    ]
    return cards


def _font(size: int):
    for path in ("C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _frame(title: str, lines: list[str], accent: str, progress: float) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), NAVY)
    draw = ImageDraw.Draw(image)
    title_font, body_font, small_font = _font(36), _font(26), _font(17)
    draw.rounded_rectangle((48, 42, WIDTH - 48, HEIGHT - 42), radius=24, fill="#192438")
    draw.text((88, 82), "AXIOMSYNAPSE  /  PROGRAM REUSE", font=small_font, fill=MUTED)
    draw.text((88, 142), title, font=title_font, fill=accent)
    for index, line in enumerate(lines):
        draw.text((96, 245 + index * 58), line, font=body_font, fill=WHITE)
    draw.rounded_rectangle((88, HEIGHT - 112, WIDTH - 88, HEIGHT - 92), radius=10, fill="#29364d")
    draw.rounded_rectangle((88, HEIGHT - 112, 88 + int((WIDTH - 176) * progress), HEIGHT - 92), radius=10, fill=accent)
    draw.text((88, HEIGHT - 76), "Offline scripted-model flow; no live latency claim", font=small_font, fill=MUTED)
    return image


def render(report_path: Path, output_path: Path) -> None:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    cards = demo_cards(report)
    frames = [_frame(title, lines, accent, (index + 1) / len(cards))
              for index, (title, lines, accent, _) in enumerate(cards)]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(output_path, save_all=True, append_images=frames[1:], duration=[card[3] for card in cards],
                   loop=0, optimize=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON report produced by scripts/run_golden.py --demo")
    parser.add_argument("--output", type=Path, default=Path("docs/assets/program-reuse-demo.gif"))
    options = parser.parse_args()
    render(options.report, options.output)
    print(options.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
