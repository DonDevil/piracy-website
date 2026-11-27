import pytest


def find(truth_index, behaviour=None, style=None, avoid_popup=True, client=None):
    """Pick a (movie, mirror) whose mirror has the requested behaviour/style."""
    no_popup = set(truth_index["popups"].get("none", []))
    for item in truth_index["mirrors"].get(behaviour, []) if behaviour else \
            [i for b in truth_index["mirrors"].values() for i in b]:
        if style and item["style"] != style:
            continue
        if avoid_popup and item["movie"] not in no_popup:
            continue
        return item
    pytest.skip(f"no movie with behaviour={behaviour} style={style}")


def dismiss_overlay(page):
    """Click-jacking overlay (target=_blank) swallows the first click; click it once like a user would."""
    ov = page.locator("#fh-overlay")
    if ov.count():
        with page.context.expect_page() as pop:
            ov.click()
        pop.value.close()
