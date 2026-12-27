from xml.etree import ElementTree as ET

from webnovel_audio.feed import audio_mime, build_feed, hms, rfc822
from webnovel_audio.package import _ffmeta


def test_rr_date_formats_parse():
    # regression: the fractional-seconds + explicit-offset form must not double the tz
    assert rfc822("2026-09-07T03:06:02Z").startswith("Mon, 07 Sep 2026 03:06:02")
    assert rfc822("2026-09-08T03:56:53.0000000+00:00").startswith("Tue, 08 Sep 2026 03:56:53")
    assert rfc822("").endswith("+0000")  # falls back to now, still valid RFC822


def test_hms_and_mime():
    assert hms(1163) == "19:23"
    assert hms(3725) == "1:02:05"
    assert hms(0) == "" and hms(None) == ""
    assert audio_mime("x/y/018.opus") == "audio/ogg"
    assert audio_mime("a.m4b") == "audio/mp4"


def _series():
    return {"slug": "demo", "title": "Demo Series", "author": "Jo", "provider": "royalroad",
            "url": "https://rr/9", "cover_url": "https://cdn/x.jpg"}


def _chapter(tmp_path, ord_, status="rendered", dur=1163.0):
    p = tmp_path / f"{ord_ + 1:03d}-c.opus"
    p.write_bytes(b"OggS" + b"\0" * 900)
    return {"ord": ord_, "source_id": str(1000 + ord_), "title": f"Chapter {ord_ + 1}",
            "status": status, "audio_path": str(p) if status == "rendered" else None,
            "duration_s": dur, "published_at": f"2026-09-0{ord_ + 1}T04:00:00Z",
            "rendered_at": "2026-09-09T00:00:00"}


def test_build_feed_structure(tmp_path):
    chapters = [_chapter(tmp_path, 0), _chapter(tmp_path, 1),
                _chapter(tmp_path, 2, status="new")]
    xml = build_feed(_series(), chapters, "http://host:8080",
                     self_url="http://host:8080/feed/demo.xml")
    root = ET.fromstring(xml)
    ns = {"it": "http://www.itunes.com/dtds/podcast-1.0.dtd"}
    items = root.findall("./channel/item")
    assert len(items) == 2                              # the "new" chapter is excluded
    # newest first
    assert items[0].findtext("title") == "Chapter 2"
    enc = items[0].find("enclosure")
    assert enc.get("url").endswith("/audio/demo/002-c.opus")
    assert int(enc.get("length")) == 904
    assert enc.get("type") == "audio/ogg"
    assert items[0].findtext("it:episode", namespaces=ns) == "2"
    assert items[0].findtext("it:duration", namespaces=ns) == "19:23"
    assert items[1].findtext("guid") == "rr-1000"


def test_pubdates_never_decrease_in_chapter_order(tmp_path):
    # A re-dated cover page (ord 0) must not make later chapters look "older than
    # the newest episode": apps skip new-episode actions for those.
    chapters = [_chapter(tmp_path, i) for i in range(4)]
    chapters[0]["published_at"] = "2024-01-26T00:00:00Z"
    chapters[1]["published_at"] = "2021-05-01T00:00:00Z"
    chapters[2]["published_at"] = "2021-05-03T00:00:00Z"
    chapters[3]["published_at"] = "2021-05-02T00:00:00Z"   # out of order too
    root = ET.fromstring(build_feed(_series(), chapters, "http://h"))
    from email.utils import parsedate_to_datetime
    dates = [parsedate_to_datetime(i.findtext("pubDate"))
             for i in root.findall("./channel/item")]       # newest first
    assert dates == sorted(dates, reverse=True)
    assert dates[-1].year == 2021                           # cover page pulled back
    assert max(dates).day == 2                              # real dates kept where valid
    assert len(set(dates)) == len(dates)                    # no ties: order is never the app's guess


def test_same_time_releases_get_strictly_increasing_dates(tmp_path):
    # trinity-of-magic #48-#50: #50 dated before #49 pulled both back to one time
    chapters = [_chapter(tmp_path, i) for i in range(3)]
    for c in chapters:
        c["published_at"] = "2023-01-23T17:15:00Z"
    root = ET.fromstring(build_feed(_series(), chapters, "http://h"))
    from email.utils import parsedate_to_datetime
    dates = [parsedate_to_datetime(i.findtext("pubDate"))
             for i in root.findall("./channel/item")]       # newest first
    assert [d.second for d in dates] == [0, 59, 58]


def test_titles_without_a_number_get_the_library_number(tmp_path):
    from webnovel_audio.feed import numbered_title

    chapters = [_chapter(tmp_path, i) for i in range(3)]
    chapters[1]["title"] = "Viola Windtänzer"
    titles = lambda mode: [i.findtext("title") for i in ET.fromstring(  # noqa: E731
        build_feed(_series(), chapters, "http://h", number_titles=mode)).findall("./channel/item")]
    assert titles("auto") == ["Chapter 3", "002 · Viola Windtänzer", "Chapter 1"]
    assert titles("always") == ["003 · Chapter 3", "002 · Viola Windtänzer", "001 · Chapter 1"]
    assert titles("never") == ["Chapter 3", "Viola Windtänzer", "Chapter 1"]
    assert numbered_title("A – B", 39, 43) == "039–043 · A – B"
    assert numbered_title("x", 1200) == "1200 · x"


def test_ffmeta_chapters_are_cumulative():
    marks = [(0, 1000, "One"), (1000, 3500, "Two; a=b")]
    meta = _ffmeta("Book", "Auth", marks)
    assert meta.startswith(";FFMETADATA1")
    assert "START=1000\nEND=3500" in meta
    assert "title=Two, a-b" in meta                     # ';' and '=' sanitised


def test_show_notes_carry_provenance():
    """The feed used to say only 'Series — chapter 69'. It should carry what the
    .opus already embeds: source, dates, voice."""
    from webnovel_audio.feed import _show_notes

    series = {"title": "Sky Pride", "author": "Warby Picus"}
    chapter = {
        "title": "Chapter 15- The Calculations of Heavenly People",
        "url": "https://www.royalroad.com/fiction/107917/x/chapter/2266790/y",
        "published_at": "2025-05-09T14:00:09Z",
        "rendered_at": "2026-09-12T18:17:11",
        "volume_chapter": 16,
        "narrator": "af_nova",
    }
    vol = {"title": "V. 2 Lotuses Above, Snakes Below", "index": 2}
    plain, html = _show_notes(series, chapter, vol, 69, "13:22")

    assert "V. 2 Lotuses Above, Snakes Below" in plain
    assert "by Warby Picus" in plain
    assert "published 2025-05-09" in plain and "narrated 2026-09-12" in plain
    assert "af_nova" in plain and "13:22" in plain
    assert chapter["url"] in plain
    assert "Not an official audiobook" in plain
    # the positional number must NOT be asserted as a chapter number: it drifts
    # from the author's numbering whenever a volume contains an interstitial
    assert "chapter 16" not in plain
    # ...but it is printed, labelled, so a chapter can be named from a phone
    assert "narrated 2026-09-12 · library #69 · 13:22" in plain
    # html variant has a real clickable link, correctly quoted
    assert f'<a href="{chapter["url"]}">' in html
    assert "<p>" in html and "]]>" not in html


def test_show_notes_without_volume_or_voice():
    from webnovel_audio.feed import _show_notes

    plain, html = _show_notes({"title": "Demo", "author": ""},
                              {"title": "Ch 1", "url": "", "published_at": "",
                               "rendered_at": "", "volume_chapter": None,
                               "narrator": ""}, None, 1, "")
    assert "Demo" in plain and "Source:" not in plain
    assert "Narrated by webnovel-audio" in plain
    assert html.startswith("<p>")


def test_show_notes_credit_the_author_and_link_their_support_pages(tmp_path):
    import json
    s = _series() | {"author_url": "https://www.royalroad.com/profile/222",
                     "support_urls": json.dumps(["https://www.patreon.com/RealA",
                                                 "https://paypal.me/RealA"])}
    root = ET.fromstring(build_feed(s, [_chapter(tmp_path, 0)], "http://h"))
    item = root.find("./channel/item")
    desc = item.findtext("description")
    assert "Author: Jo — https://www.royalroad.com/profile/222" in desc
    assert "Patreon https://www.patreon.com/RealA" in desc and "PayPal" in desc
    html = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
    assert '<a href="https://www.patreon.com/RealA">Patreon</a>' in html
    assert "Support the author" in root.findtext("./channel/description")
    # a series with no credits has no empty "Support" line
    bare = ET.fromstring(build_feed(_series(), [_chapter(tmp_path, 0)], "http://h"))
    assert "Support" not in bare.find("./channel/item").findtext("description")
