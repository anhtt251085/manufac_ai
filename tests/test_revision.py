from manufac_ai.revision import ChangeKind, diff_requirements, summary


def test_detects_changed_tolerance_by_id(req):
    old = [req("D1", "10.00", "9.95", "10.05")]
    new = [req("D1", "10.00", "9.98", "10.02")]
    (c,) = diff_requirements(old, new)
    assert c.kind is ChangeKind.CHANGED
    assert set(c.changed_fields) >= {"lower", "upper"}


def test_precision_only_edit_is_caught_via_text(req):
    old = [req("D1", "10.0", "9.9", "10.1", text="10.0 ±0.1")]
    new = [req("D1", "10.00", "9.90", "10.10", text="10.00 ±0.10")]
    (c,) = diff_requirements(old, new)
    assert c.kind is ChangeKind.CHANGED and c.changed_fields == ("original_text",)


def test_matches_renumbered_by_position(req):
    old = [req("D1", bbox=(100, 100, 140, 110))]
    new = [req("X7", bbox=(103, 101, 143, 111))]
    (c,) = diff_requirements(old, new)
    assert c.kind is ChangeKind.UNCHANGED and c.old.id == "D1"


def test_ambiguous_match_requires_confirmation(req):
    old = [req("A", bbox=(100, 100, 140, 110)), req("B", bbox=(108, 104, 148, 114))]
    new = [req("Z", bbox=(104, 102, 144, 112))]
    changes = diff_requirements(old, new)
    amb = [c for c in changes if c.kind is ChangeKind.AMBIGUOUS]
    assert len(amb) == 1 and amb[0].needs_confirmation
    assert amb[0].candidates == ("A", "B")
    # Candidates are not silently reported as removed.
    assert not [c for c in changes if c.kind is ChangeKind.REMOVED]


def test_added_and_removed(req):
    old = [req("D1"), req("D2", "20", "19.9", "20.1", bbox=(400, 400, 440, 410))]
    new = [req("D1"), req("D3", "30", "29.9", "30.1", bbox=(10, 10, 40, 20))]
    s = summary(diff_requirements(old, new))
    assert s["added"] == 1 and s["removed"] == 1 and s["unchanged"] == 1


def test_parser_ids_are_not_trusted_across_revisions(req):
    """Inserting a callout shifts reading-order ids; matching must use position."""
    old = [req("C1", "10", "9.9", "10.1", bbox=(100, 100, 140, 110)),
           req("C2", "20", "19.9", "20.1", bbox=(300, 300, 340, 310))]
    new = [req("C1", "5", "4.9", "5.1", bbox=(50, 20, 80, 30)),  # new callout near the top
           req("C2", "10", "9.9", "10.1", bbox=(100, 100, 140, 110)),
           req("C3", "20", "19.9", "20.1", bbox=(300, 300, 340, 310))]
    changes = diff_requirements(old, new, match_ids=False)
    s = summary(changes)
    assert s == {**s, "added": 1, "unchanged": 2, "changed": 0, "removed": 0}
    pairs = {c.new.id: c.old.id for c in changes if c.old and c.new}
    assert pairs == {"C2": "C1", "C3": "C2"}


def test_moved_callout_with_same_text_is_matched(req):
    old = [req("C1", "10", "9.9", "10.1", bbox=(100, 100, 140, 110), text="10 ±0.1")]
    new = [req("C1", "10", "9.9", "10.1", bbox=(500, 400, 540, 410), text="10 ±0.1")]
    (c,) = diff_requirements(old, new, match_ids=False)
    assert c.kind is ChangeKind.UNCHANGED
