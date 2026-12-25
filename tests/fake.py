"""Small made-up PDFs and a stand-in reader, so that the tests need no models, no GPU and no real papers."""
from assimilator.readers.client import ReaderError, ReaderStopped

SENTENCE = "Cracks in concrete surfaces are measured by many inspection teams each year [{0}], and method {0} gives result {0}."
BODY = " ".join(SENTENCE.format(n) for n in range(1, 15))


def paper_markdown(body=BODY):
    return f"# A title\n\n## Abstract\n\nShort.\n\n## 1. Introduction\n\n{body}\n\n## 2. Methods\n\nMore."


def make_pdf(path, pages=("",)):
    """Write a PDF with one string of text per page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        words = text.split()
        lines = [" ".join(words[i:i + 10]) for i in range(0, len(words), 10)]
        content = "BT /F1 9 Tf 40 780 Td 11 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {len(objects)} 0 R "
                       "/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    data, places = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        places.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n".encode()
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    start = len(data)
    data += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode()
    path.write_bytes(data)
    return path


class FakeClient:
    """Answers with prepared Markdown. A value of "error" or "crash" makes the reader fail for that file."""

    def __init__(self, answers, calls=None):
        self.answers, self.calls = answers, calls if calls is not None else []

    def read(self, pdf, first, last):
        self.calls.append((pdf.name, first, last))
        answer = self.answers[pdf.name]
        if isinstance(answer, list):  # a list gives a different answer each time
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if answer == "error":
            raise ReaderError("bad page")
        if answer == "crash":
            raise ReaderStopped("gone")
        return answer

    def close(self):
        self.calls.append("closed")

    def kill(self):
        self.calls.append("killed")
