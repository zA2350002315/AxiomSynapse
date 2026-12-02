import json

from PIL import Image, ImageSequence

from scripts.render_demo_gif import demo_cards, render


def _report():
    return {"results": [{"id": "line-count", "program_id": "p1", "recovery_ok": True, "runs": [
        {"stage": "first", "passed": True, "steps": 3},
        {"stage": "reuse", "passed": True, "program": {"status": "verified"}},
        {"stage": "changed-input", "passed": True, "program": {"status": "invalidated"}},
    ]}]}


def test_demo_animation_shows_real_flow_and_limits():
    cards = demo_cards(_report())

    assert len(cards) == 6
    assert sum(card[3] for card in cards) == 45_000
    assert any("verified" in " ".join(card[1]) for card in cards)
    assert any("invalidated" in " ".join(card[1]) for card in cards)
    assert any("does not measure live-model" in " ".join(card[1]).lower() for card in cards)


def test_render_writes_a_45_second_gif(tmp_path):
    report = tmp_path / "report.json"
    output = tmp_path / "demo.gif"
    report.write_text(json.dumps(_report()), encoding="utf-8")

    render(report, output)

    with Image.open(output) as image:
        assert image.format == "GIF"
        assert image.n_frames == 6
        assert sum(frame.info.get("duration", 0) for frame in ImageSequence.Iterator(image)) == 45_000
