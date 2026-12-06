"""Unit tests for contents-page parsing and chunk → chapter assignment."""

from app.services.toc_service import assign_chapters, find_toc, parse_toc

OCR_TOC = """Preface text
CONTENTS
S. No
Topic
Page
No.
1
All About Myself.
1
2
Our Body
4
3
Sense Organs
11
1
All About Myself
I will learn about:
"""


def test_parse_toc_one_value_per_line():
    toc = parse_toc(OCR_TOC)
    assert [(e.number, e.title, e.page) for e in toc] == [
        (1, "All About Myself", 1), (2, "Our Body", 4), (3, "Sense Organs", 11),
    ]


def test_parse_toc_single_line_entries():
    toc = parse_toc("Contents\n1 Plants ....... 3\n2 Animals ....... 10\n3. Water 18\n")
    assert [(e.number, e.title, e.page) for e in toc] == [(1, "Plants", 3), (2, "Animals", 10), (3, "Water", 18)]


def test_parse_toc_needs_a_contents_heading():
    assert parse_toc("1\nPlants\n3\n2\nAnimals\n10") == []


def test_assign_chapters_uses_intro_marker_and_wrapped_titles():
    chunks = [
        ("c0", "Cover\nCONTENTS\n1\nOur Body\n4\n2\nSense Organs\n11\n3\nPlaces in My Neighbourhood\n20"),
        ("c1", "1\nOur Body\nI will learn about:\n· body parts\nSense Organs\nSense organs help us."),  # section, not chapter 2
        ("c2", "1. Name the sense organs.\nExercise text"),
        ("c3", "2\nSense Organs\nI will learn about:\n· uses of sense organs"),
        ("c4", "More about senses"),
        ("c5", "3\nPlaces in My\nNeighbourhood\nI will learn about:\n· parks"),
    ]
    toc = find_toc(chunks)
    mapping, warnings = assign_chapters(chunks, toc)

    assert warnings == []
    assert mapping == {
        "c0": None,
        "c1": "Our Body",
        "c2": "Our Body",
        "c3": "Sense Organs",
        "c4": "Sense Organs",
        "c5": "Places in My Neighbourhood",
    }


def test_assign_chapters_warns_about_missing_chapter():
    chunks = [("c0", "CONTENTS\n1\nWater\n2\n2\nAir\n5"), ("c1", "1\nWater\nI will learn about:\nrain")]
    mapping, warnings = assign_chapters(chunks, find_toc(chunks))
    assert mapping["c1"] == "Water"
    assert warnings == ["Chapter 2 'Air' not found in the text"]
