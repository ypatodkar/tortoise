"""Remove CodeRabbit annotations from the GitHub PR text shared with the reviewer."""

import re


RELEASE_NOTES = re.compile(
    r"<!--\s*this\s+is\s+an\s+auto-generated\s+comment:\s*release\s+notes\s+by\s+coderabbit\.ai\s*-->"
    r".*?(?:<!--\s*end\s+of\s+auto-generated\s+comment:\s*release\s+notes\s+by\s+coderabbit\.ai\s*-->|\Z)",
    re.IGNORECASE | re.DOTALL,
)
REVIEW_STACK = re.compile(
    r"<!--\s*review_stack_entry_start\s*-->.*?(?:<!--\s*review_stack_entry_end\s*-->|\Z)",
    re.IGNORECASE | re.DOTALL,
)
GENERATED_TAIL = re.compile(
    r"<!--\s*coderabbit-ai-generated:v\d+\s*-->"
    r"|^[ \t]*(?:>[ \t]*)*(?:#{1,6}[ \t]+)?(?:\*\*)?(?:"
    r"(?:summary|walkthrough|review|findings)[ \t]+by[ \t]+coderabbit(?:\.ai)?\b"
    r"|coderabbit(?:\.ai)?[ \t]+(?:summary|walkthrough|review|findings)[ \t#]*(?=\r?$)"
    r"|@?coderabbit(?:ai|\.ai)?(?:[ \t]*\[bot\])?(?:[ \t]+(?:summary|walkthrough|review|findings))?[ \t]*:)",
    re.IGNORECASE | re.MULTILINE,
)
SUMMARY_COMMAND = re.compile(r"^[ \t]*@coderabbitai[ \t]+summary[ \t]*\r?$", re.IGNORECASE | re.MULTILINE)
HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)


def reviewer_text(text):
    text = RELEASE_NOTES.sub("", text)
    text = REVIEW_STACK.sub("", text)
    # A copied summary may have a clear start and no closing marker. Stop there.
    if generated := GENERATED_TAIL.search(text):
        text = text[:generated.start()]
    return HTML_COMMENT.sub("", SUMMARY_COMMAND.sub("", text)).strip()
