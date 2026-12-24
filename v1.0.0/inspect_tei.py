# inspect_tei.py
import sys, re
from lxml import etree

XML_PARSER = etree.XMLParser(recover=True, huge_tree=True)

def xp(node, expr): return node.xpath(expr)
def norm(s): return re.sub(r"\s+", " ", (s or "").strip()).lower()

tei = etree.parse(sys.argv[1], parser=XML_PARSER).getroot()

# List section heads
heads = []
for h in xp(tei, "//*[local-name()='body']/*[local-name()='div']/*[local-name()='head']"):
    heads.append(re.sub(r"\s+", " ", "".join(h.itertext())).strip())
print("Heads:", " | ".join(heads) or "(none)")

# Show first body div text length + first 400 chars
divs = xp(tei, "//*[local-name()='body']/*[local-name()='div']")
if not divs:
    print("No body divs found"); sys.exit(0)

first = divs[0]
text = re.sub(r"\s+", " ", "".join(first.itertext())).strip()
h = xp(first, "./*[local-name()='head']")
htext = re.sub(r"\s+", " ", "".join(h[0].itertext())).strip() if h else "(no head)"
print(f"First div head: {htext}")
print(f"First div length: {len(text)}")
print("Preview:", text[:400])