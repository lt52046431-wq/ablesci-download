import sys

from pypdf import PdfReader


if __name__ == "__main__":
    reader = PdfReader(sys.argv[1])
    for page in reader.pages[:2]:
        print(page.extract_text() or "")
