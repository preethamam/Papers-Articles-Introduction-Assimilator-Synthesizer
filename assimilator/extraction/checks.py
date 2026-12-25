"""Decide whether an extracted introduction needs a person to look at it."""
import re
import unicodedata
from dataclasses import dataclass

from .cleanup import BIO, EMAIL, NOTICE_ANY

INVENTED_RUN = 3  # words in a row that are not in the PDF
REPEAT_RUN = 20  # words in a row that appear twice
READABLE_SHARE = 0.7  # below this, the PDF's stored text is unusable for checking
SHORT_WORDS, LONG_WORDS = 150, 5000
CITATION = re.compile(r"\[[^\]]*\d[^\]]*\]|\([^()]*\b(?:19|20)\d\d[a-z]?\b[^()]*\)|\b(?:19|20)\d\d\)|\^\{?[\d,\s\-\u2013]+\}?|<sup>|[\u00b9\u00b2\u00b3\u2070-\u2079]")

# Publisher or author text that was merged into a paragraph, where the clean-up can't remove it safely.
LEFTOVER = re.compile(
    r"\babbreviations?\s*:|\bcorresponding authors?\b|\bmanuscript (?:received|submitted)\b|\beditor in charge\b"
    r"|\b(?:supported|funded|sponsored) (?:in part )?by\b.{0,80}\b(?:grant|foundation|program|fund|project)\b",
    re.I,
)


@dataclass(frozen=True)
class Flag:
    code: str
    message: str  # shown to the user


def words(text):
    """Words in lower case. Ignores line breaks, hyphens, markup and the type of dash."""
    text = re.sub(r"\\times(?![a-zA-Z])", " ", text)
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"<[^>]+>|[#$^{}|*\\]", " ", text).replace("&amp;", "&")
    text = re.sub(r"(?<=\d)[-\u2010\u2011](?=\d)", " ", text)
    text = re.sub(r"[-\u2010\u2011\u00ad\ufffe\uffff]\s*", "", text)
    text = re.sub(r"(?<=[^\W\d_]{3})(?=\d)", " ", text)
    return re.findall(r"[^\W_]+", text.lower())


def not_in_pdf(text, pdf_text):
    """Return (runs of words that are not in the PDF, share of words that are)."""
    source = "".join(words(pdf_text))
    found_words = words(text)
    runs, run, matched = [], [], 0
    for i, word in enumerate(found_words):
        windows = (found_words[max(0, i - 2):i + 1], found_words[max(0, i - 1):i + 2], found_words[i:i + 3])
        if any(len(w) == 3 and "".join(w) in source for w in windows):
            matched += 1
            if len(run) >= INVENTED_RUN:
                runs.append(" ".join(run))
            run = []
        else:
            run.append(word)
    if len(run) >= INVENTED_RUN:
        runs.append(" ".join(run))
    return runs, matched / len(found_words) if found_words else 0.0


def repeated_words(text):
    """How many words belong to a passage that has already appeared."""
    found_words = words(text)
    seen, repeated = set(), set()
    for i in range(len(found_words) - REPEAT_RUN + 1):
        window = tuple(found_words[i:i + REPEAT_RUN])
        if window in seen:
            repeated.update(range(i, i + REPEAT_RUN))
        seen.add(window)
    return len(repeated)


def find_flags(text, status, scanned, pdf_text):
    """Every reason to doubt this introduction, most serious first."""
    count = len(text.split())
    if not count:
        return [Flag("not_found", "No introduction was found.")]
    flags = []
    if not scanned:
        runs, share = not_in_pdf(text, pdf_text)
        if share < READABLE_SHARE:
            flags.append(Flag("unchecked", "The words could not be checked, because the text stored in the PDF is unreadable."))
        elif runs:
            shown = "; ".join(f'"{run}"' for run in runs[:3])
            flags.append(Flag("not_in_pdf", f"These words are not in the PDF's own text: {shown}."))
    repeats = repeated_words(text)
    if repeats:
        flags.append(Flag("repeated", f"About {repeats} words appear twice."))
    leftover = next((match for pattern in (EMAIL, NOTICE_ANY, BIO, LEFTOVER) if (match := pattern.search(text))), None)
    if leftover:
        flags.append(Flag("leftover", f'Publisher or author details may be mixed in, near "{leftover[0][:60]}".'))
    if status == "guessed":
        flags.append(Flag("guessed", "There is no Introduction heading, so the start and end are a guess."))
    if status == "recovered":
        flags.append(Flag("recovered", "The Introduction heading was read after its own text, so check the start."))
    if status == "no_end":
        flags.append(Flag("no_end", "The end was not found, so later sections may be included."))
    if status == "unsure_end":
        flags.append(Flag("unsure_end", "The sections are not numbered, so check that the introduction doesn't continue under the next heading."))
    if count < SHORT_WORDS:
        flags.append(Flag("short", f"The introduction has only {count} words."))
    if count > LONG_WORDS:
        flags.append(Flag("long", f"The introduction has {count} words, which is unusually long."))
    if not CITATION.search(text):
        flags.append(Flag("no_citations", "No citation markers were recognised."))
    if scanned:
        flags.append(Flag("scan", "This is a scanned paper, so its words can't be checked automatically."))
    return flags
