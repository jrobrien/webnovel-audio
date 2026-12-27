from webnovel_audio.normalize import (
    int_to_words,
    is_scene_break,
    load_blocks_from_text,
    normalize_heading,
    normalize_system,
    normalize_text,
)
from webnovel_audio.segment import split_sentences, split_with_offsets


def test_curly_quotes_flattened():
    assert normalize_text("“Hi,” he said’s") == '"Hi," he said\'s'


def test_lvl_expanded():
    assert "level" in normalize_text("reached Lvl 5").lower()
    assert "lvl" not in normalize_text("reached Lvl 5").lower()


def test_integers_to_words():
    assert normalize_text("the 3 knights") == "the three knights"
    assert normalize_text("1,200 soldiers") == "one thousand two hundred soldiers"


def test_ordinals_to_words():
    assert normalize_text("his 70th level") == "his seventieth level"
    assert normalize_text("the 3rd example") == "the third example"


def test_int_to_words_basic():
    assert int_to_words(0) == "zero"
    assert int_to_words(19) == "nineteen"
    assert int_to_words(21) == "twenty-one"
    assert int_to_words(100) == "one hundred"
    assert int_to_words(1234) == "one thousand two hundred thirty-four"


def test_zero_width_stripped():
    assert normalize_text("wo​rd") == "word"


def test_scene_break_detection():
    assert is_scene_break("***")
    assert is_scene_break("* * *")
    assert is_scene_break("- - -")
    assert not is_scene_break("The end.")


def test_blocks_and_scene_break():
    raw = "Para one.\n\n***\n\nPara two.\n"
    blocks = load_blocks_from_text(raw)
    assert [b.kind for b in blocks] == ["paragraph", "scene_break", "paragraph"]


def test_sentence_split_keeps_ellipsis_and_abbrev():
    text = 'Mr. Egbert waved. "Resk didn’t teach us that…" He smiled.'
    parts = split_sentences(normalize_text(text))
    assert parts[0].startswith("Mr. Egbert waved.")
    assert any(p.endswith("…\"") or p.endswith("…") for p in parts)


def test_split_with_offsets_are_exact():
    s = 'Mara grimaced. Ahh well, worth a shot.'
    parts = split_with_offsets(s)
    for sent, a, b in parts:
        assert s[a:b] == sent
    assert [p[0] for p in parts] == ["Mara grimaced.", "Ahh well, worth a shot."]


def test_decimals_and_symbols():
    assert normalize_text("it hit 2.5 times") == "it hit two point five times"
    assert normalize_text("down 50% now") == "down fifty percent now"
    assert normalize_text("weapons e.g. swords") == "weapons for example swords"
    assert normalize_text("wait . . . what") == "wait … what"
    assert normalize_text("HP is 20 & rising").endswith("and rising")


def test_heading_normalization():
    assert normalize_heading("1- Blade Of Old") == "Chapter One. Blade Of Old"
    assert normalize_heading("Chapter 12: The Return") == "Chapter Twelve. The Return"
    assert normalize_heading("Prologue") == "Prologue"


def test_system_line_normalization():
    out = normalize_system("HP: 40/50  STR: 12  [Skill] -> [Power]")
    assert "hit points" in out
    assert "forty out of fifty" in out
    assert "Strength" in out
    assert "->" not in out and "[" not in out


def test_foreign_scripts_and_inverted_punct_dropped():
    # non-Latin letters can't be spoken; the g2p emits "chinese letter …"
    assert normalize_text("He said 你好 to me, Kevin?") == "He said to me, Kevin?"
    assert normalize_text("The word Привет appeared.") == "The word appeared."
    # inverted ¿ ¡ removed; the trailing ? ! (and its intonation) stay
    assert normalize_text("¡Hola! ¿Cómo estás?") == "Hola! Cómo estás?"
    # accented Latin is kept — espeak reads it in English, no accent switch
    assert normalize_text("Renée met señor Núñez. Nǐ hǎo, Li?") == \
        "Renée met señor Núñez. Nǐ hǎo, Li?"


def test_allcaps_shouting_is_calmed():
    # espeak spells short all-caps tokens as letters (IT -> "eye-tee")
    assert normalize_text('"DAMN IT!"') == '"damn it!"'
    assert normalize_text("Help US, please.") == "Help us, please."
    assert normalize_text("GET OUT OF MY HOUSE.") == "get out of my house."
    assert normalize_text("I said IT, not US.") == "I said it, not us."
    # real acronyms survive (lone, 3+ letters); labelled numerals become words
    assert normalize_text("The FBI called about a USB drive.") == \
        "The FBI called about a USB drive."
    assert normalize_text("Chapter IV: The Return") == "Chapter four: The Return"
    # stat boxes keep their acronyms
    assert "DR" in normalize_system("DR: 5  Block: 10")


def test_tight_number_hyphen_is_a_range_not_subtraction():
    assert normalize_text("pages 1-4") == "pages one to four"
    assert normalize_text("1–4 days") == "one to four days"
    assert normalize_text("a 10-15% gain") == "a ten to fifteen percent gain"
    assert normalize_text("1,000-2,000 men") == "one thousand to two thousand men"
    assert normalize_text("rank 3-4-5") == "rank three to four to five"
    # spaced is arithmetic; compounds with a letter are left alone
    assert normalize_text("he lost 5 - 3") == "he lost five minus three"
    assert normalize_text("a 10-year-old") == "a ten-year-old"


def test_leading_sign_is_spoken():
    assert normalize_text("Strength +2, Speed -1") == "Strength plus two, Speed minus one"
    assert normalize_text("-4 degrees") == "minus four degrees"


def test_tilde_is_a_drawn_out_marker_not_a_symbol():
    from webnovel_audio.normalize import normalize_text as n
    assert n('"Oh, Disciple~"') == '"Oh, Disciple"'     # quotes are the dialogue splitter's business
    assert n("Thank you~ for coming~!") == "Thank you, for coming!"       # pause only where a word follows
    assert n("Ah~ no, no, I never would,") == "Ah, no, no, I never would,"
    assert n("Down the mountain now I go~~") == "Down the mountain now I go"
    assert n("~") == ""
    assert "tilde" not in n("Hmm~").lower() and "~" not in n("Hmm~")
    # numbers keep their meaning
    assert n("about 5~10 days") == "about five to ten days"
    assert n("~100 of them") == "about one hundred of them"


def test_latin_extended_additional_is_folded_to_base_letters():
    """ṃ, ṛ, ẵ… were spelled out letter by letter by the g2p ("Latin small letter m with
    dot below"); ā, ś, ë, é already worked and stay."""
    from webnovel_audio.normalize import normalize_text as n
    assert n("barred from entering Saṃsāra.") == "barred from entering Samsāra."
    assert n("Kṛṣṇa and Śiva") == "Krsna and Śiva"
    assert n("Đà Nẵng") == "Đà Nang"
    assert n("Straẞe") == "StraSSe"
    for kept in ("Xiāo", "café", "Brontë", "résumé", "Łódź", "naïve"):
        assert n(kept) == kept


def test_zalgo_glitch_text_reads_as_its_letters():
    """cursed-relic-collector 13: a corrupted voice written with stacked combining marks. A quote
    holding only marks became an empty segment and failed the whole chapter."""
    from webnovel_audio.normalize import normalize_text as n
    zalgo = "“̴̨̡̎W̴͓̭̝͛͋h̷̩̹̆̽̑ḁ̴̗̌t̷̬̗͑̋̅ ̷͎̈́̑̎ä̶͙̻̥́r̷͙̜̱͘è̸̟͘ ̵̩̓̾ÿ̷̙̠́͘o̵̝̩̾̓u̴̢̟̩͆ ̴̛̩͖̿͌d̴̼̦͊̋͝ͅờ̵̟̙̳͝i̵̫̓͒̄n̵͎̘̾̏̓g̴̼͚̞͒̚ ̴̬̬̥͗͐̍h̸̡̩̼̿͂è̶̙̉r̵̰̈́e̸̪̱̳͝?̸͕̊͘”̷̨̙̙̈́” she said."
    out = n(zalgo)
    assert "What are you doing here?" in out.replace("’", "'") or "What are you doing here" in out
    assert all(not ("̀" <= c <= "ͯ") for c in out)
    assert n("̷̨̙̙̈́") == ""                       # marks alone: nothing to say, not an error
    for kept in ("café", "naïve", "Xiāo", "résumé", "Brontë"):
        assert n(kept) == kept                      # NFC-composed accents are letters, not marks


def test_star_ratings_are_spoken_as_stars_not_asterisks():
    # a stat box rates things in asterisks; the g2p said each one, and a lone
    # star was swallowed by the italic stripper along with the text after it
    assert (normalize_text("Offense: ***** Defense: *** Speed: * Regeneration: ****")
            == "Offense: five stars Defense: three stars Speed: one star Regeneration: four stars")
    assert (normalize_text("A 1 * increase. Limit: 2 *, Maximum 5* Rating.")
            == "A one star increase. Limit: two stars, Maximum five stars Rating.")


def test_asterisks_that_are_not_ratings_are_left_alone():
    # italics still strip, and a censored word keeps its stars (not "four stars")
    assert normalize_text("*Why?* she asked") == "Why? she asked"
    assert "stars" not in normalize_text("What the f*** was that")


def test_rank_abbreviations_are_spoken_as_the_rank():
    from webnovel_audio.normalize import normalize_text
    cases = {
        "2LT Hale saluted.": "second lieutenant Hale saluted.",
        "2nd Lt. Hale and 1st Lt. Ross": "second lieutenant Hale and first lieutenant Ross",
        "Capt. Voss, Sgt. Pike, Cpl Dune": "captain Voss, sergeant Pike, corporal Dune",
        "LTC Marsh, Lt. Col. Ames, LtCol Bo": "lieutenant colonel Marsh, lieutenant colonel Ames, lieutenant colonel Bo",
        "SSgt Roe and 1SG Tan": "staff sergeant Roe and first sergeant Tan",
        "PO2 Reyes": "petty officer second class Reyes",
        "Col. Sanders": "colonel Sanders",
    }
    for src, want in cases.items():
        assert normalize_text(src) == want
    # a bare word that merely looks like a rank is left alone
    assert normalize_text("Col Sanders, the col of data, He is a Major.") == \
        "Col Sanders, the col of data, He is a Major."


def test_roman_numerals_after_labels_and_in_parens():
    n = normalize_text
    assert n("a Class I, Class II and Class V threat") == "a Class one, Class two and Class five threat"
    assert n("Mark IV, level II, Chapter IX") == "Mark four, level two, Chapter nine"
    assert n("Mark I-D, Model III-D") == "Mark one D, Model three D"
    assert n("Class I--catalogues") == "Class one — catalogues"
    # a book's structural labels, in title case or all caps
    assert n("Epilogue II, Prologue I: The Fall") == "Epilogue two, Prologue one: The Fall"
    assert n("Part III, Book IV, Volume II, Act V, Arc VI, Interlude IX") == \
        "Part three, Book four, Volume two, Act five, Arc six, Interlude nine"
    assert n("EPILOGUE II").endswith("two")
    assert n("the part I liked, a book I read") == "the part I liked, a book I read"
    # titles: a part number in parentheses, up through the high twenties and beyond
    assert n("Dread and Quiet (VII)") == "Dread and Quiet (seven)"
    assert n("Part (XXVII)") == "Part (twenty-seven)"
    # the pronoun and non-numerals are left alone
    assert n("Might I suggest it") == "Might I suggest it"
    assert n("the level I reached; Class I'd") == "the level I reached; Class I'd"
    assert n("(IIII) (VX)") == "(IIII) (VX)"


def test_hyphenated_y_suffix_is_joined():
    assert normalize_text("a plastic-y taste") == "a plasticky taste"
    assert normalize_text("same-y and citrus-y") == "samey and citrusy"
    assert normalize_text("X-y and well-y-known") == "X-y and well-y-known"
