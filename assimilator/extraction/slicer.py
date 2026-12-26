"""Cut the introduction out of a paper's Markdown. The same rules apply to every reader."""
import re

from .cleanup import clean, reason

HEADING = re.compile(r"^\s*(?:#{1,6}\s+|\*\*)(.+?)(?:\*\*)?\s*$")
NUMBER = re.compile(r"^(?:chapter\s+)?(?:(\d{1,2})(?:\.\d+)*|([IVX]{1,5}))(?=[\s.|:)]|$)[\s.|:)]*", re.I)
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
KEYWORDS = re.compile(r"^\W*(?:key\s?words?|index terms)\b", re.I)
CONTENTS_LINE = re.compile(r"\.{4,}|(?:\. ){3,}")  # "Introduction ........ 5"

# Headings that can stand inside an introduction without ending it. Only the paragraph below is dropped.
SKIP = re.compile(
    r"^(abstract|a b s t r a c t|summary|keywords?|index terms|correspondence|corresponding authors?"
    r"|funding information|article info)\b",
    re.I,
)
# Headings that end an introduction which has no heading of its own.
NEXT_SECTION = re.compile(
    r"^(?:results?|(?:materials?|data|experiments?|experimental|methods?|methodology|proposed|approach|study area"
    r"|discussion|conclusions?|related work|literature|studies|state of the art|(?:research )?(?:objectives?|aims?))\b)",
    re.I,
)

ABSTRACT_WORDS = 60  # the first paragraph this long after the title is taken to be the abstract
GUESS_WORDS = 150  # a guessed introduction shorter than this is rejected
SHORT_WORDS = 12  # a guessed introduction can't start with a shorter line, such as an author's name or job title
EMPTY_WORDS = 30  # a section shorter than this counts as empty
ABOVE_WORDS = 50


def split_heading(line):
    """Return (main section number or None, title) for a heading line, else None."""
    match = HEADING.match(line)
    if not match:
        return None
    text = re.sub(r"[*$^{}\\]", "", match.group(1)).strip()
    number = NUMBER.match(text)
    if not number:
        return None, text
    value = int(number.group(1)) if number.group(1) else ROMAN.get(number.group(2).upper())
    return value, text[number.end():].strip()


def is_stray(heading):
    """A reader sometimes marks a notice, a caption or a citation as a heading, such as "(c) ASCE" or "[23,34]"."""
    number, title = heading
    if not title:
        return False
    return (number is None and not re.search(r"[^\W\d_]{3}", title)) or reason(title) in ("notice", "caption", "contact")


def is_intro_heading(line):
    heading = split_heading(line)
    return bool(
        heading
        and re.sub(r"[^a-z]", "", heading[1].lower()).startswith("introduction")
        and not CONTENTS_LINE.search(line)
    )


def slice_introduction(markdown):
    """Return (text, status).

    ok          found under its heading, up to the next main section
    unsure_end  the same, but the sections are not numbered and the next heading could be a subheading
    recovered   the heading was placed after its own text
    guessed     the paper has no Introduction heading
    no_end      no next section found in the pages read so far
    no_heading  nothing found
    """
    text, status = _cut_at_headings(markdown)
    if status == "no_heading":
        text = _guess(markdown)
        return (text, "guessed") if len(text.split()) >= GUESS_WORDS else ("", "no_heading")
    if status in ("ok", "unsure_end") and len(clean(text, markdown)[0].split()) < EMPTY_WORDS:
        lines = markdown.split("\n")
        start = next(i for i, line in enumerate(lines) if is_intro_heading(line))
        above = _text_above(lines, start)
        if len(above.split()) >= ABOVE_WORDS:
            return above + "\n\n" + text, "recovered"
    return text, status


def _cut_at_headings(markdown):
    lines = markdown.split("\n")
    start = section = previous = None
    for i, line in enumerate(lines):
        heading = split_heading(line)
        if is_intro_heading(line):
            start = i
            section = heading[0] if heading[0] is not None else previous
            break
        if heading:
            previous = heading[0] if not heading[1] else None  # "Chapter 1" alone, title on the next line
        elif line.strip():
            previous = None
    if start is None:
        return "", "no_heading"

    kept = []
    skipping = False
    for line in lines[start + 1:]:
        heading = split_heading(line)
        if not heading:
            if not skipping:
                kept.append(line)
            elif line.strip():
                skipping = False
            continue
        number, title = heading
        if SKIP.match(title):
            skipping = True
            continue
        if is_stray(heading):
            continue
        if section is None and not "".join(kept).strip() and re.search(r"^[#*\s]*\d+\.\d", line):
            section = number  # "Introduction", then "1.1 ..."
        if section is not None and number == section:  # 1.1 and 1.2 belong to section 1
            skipping = False
            kept.append(line)
            continue
        if section is not None and number is None and not kept:
            continue
        if section is None or number is not None:
            sure = section is not None or number is not None or NEXT_SECTION.match(title)
            return "\n".join(kept).strip(), "ok" if sure else "unsure_end"
        skipping = False
        kept.append(line)  # an unnumbered heading in a numbered paper
    return "\n".join(kept).strip(), "no_end"


def _text_above(lines, start):
    """Text between the keywords and a heading placed after its own text. "" if there are no keywords to stop at."""
    for i in range(start - 1, -1, -1):
        if KEYWORDS.match(re.sub(r"^\s*#+\s*", "", lines[i])):
            if split_heading(lines[i]):  # the keywords themselves are the next paragraph
                i = next((j for j in range(i + 1, start) if lines[j].strip()), start)
            return "\n".join(lines[i + 1:start]).strip()
        if split_heading(lines[i]):
            return ""
    return ""


def _guess(markdown):
    """No Introduction heading: skip the abstract, then read to the next main section. "" without a clear end."""
    lines = markdown.split("\n")
    title = next((i for i, line in enumerate(lines) if split_heading(line)), None)
    if title is None:
        return ""
    after_abstract = started = False
    kept = []
    for line in lines[title + 1:]:
        heading = split_heading(line)
        if heading:
            if is_stray(heading):
                continue
            if after_abstract and NEXT_SECTION.match(heading[1]):
                return "\n".join(kept).strip()
            if after_abstract and len(heading[1].split()) > 1:  # not stray labels such as OPEN
                kept.append(line)
        elif after_abstract:
            if KEYWORDS.match(line):
                continue
            if not started and line.strip():
                started = len(line.split()) >= SHORT_WORDS
                if not started:
                    kept.clear()  # also drops the heading above it, such as "About the authors"
                    continue
            kept.append(line)
        elif len(line.split()) >= ABSTRACT_WORDS and not reason(line):
            after_abstract = True
    return ""
