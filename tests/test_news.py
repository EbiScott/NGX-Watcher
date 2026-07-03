from ngx_watcher.engines.news import jaccard, normalise, strip_publisher, tokenize


def test_strip_publisher():
    assert strip_publisher("CBN raises MPR to 27.5% - Nairametrics") == \
        "CBN raises MPR to 27.5%"
    assert strip_publisher("No publisher suffix here") == "No publisher suffix here"


def test_same_story_different_wording_is_near_dup():
    a = tokenize("CBN raises MPR to 27.5% as MPC holds first 2026 meeting - Nairametrics")
    b = tokenize("MPC meeting: CBN raises MPR to 27.5% - BusinessDay")
    assert jaccard(a, b) >= 0.6


def test_different_stories_are_not_dups():
    a = tokenize("CBN raises MPR to 27.5% at MPC meeting - Nairametrics")
    b = tokenize("Dangote Cement reports record Q2 profit growth - BusinessDay")
    assert jaccard(a, b) < 0.3


def test_normalise_lowercases_and_strips_punctuation():
    assert "27" in normalise("CBN raises MPR to 27.5%!")
    assert "cbn" in normalise("CBN raises MPR")


def test_jaccard_empty_sets():
    assert jaccard(set(), {"a"}) == 0.0
