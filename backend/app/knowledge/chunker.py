from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Chunk:
    source: str  # file name
    title: str  # document title
    heading: str  # section heading
    text: str

    @property
    def content(self) -> str:
        """What is searched and what the model reads: the section never travels without its headings."""
        return f"{self.title} > {self.heading}\n{self.text}"


def chunk_markdown(source: str, markdown: str) -> list[Chunk]:
    """One chunk per "##" section, so a price table is never cut in half."""
    title, heading, lines, chunks = source, "", [], []

    def flush() -> None:
        text = "\n".join(lines).strip()
        if text:
            chunks.append(Chunk(source, title, heading or "Overview", text))
        lines.clear()

    for line in markdown.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## "):
            flush()
            heading = line[3:].strip()
        else:
            lines.append(line)
    flush()
    return chunks


def load_directory(folder: Path) -> list[Chunk]:
    chunks = [c for path in sorted(folder.glob("*.md")) for c in chunk_markdown(path.name, path.read_text("utf-8"))]
    if not chunks:
        raise RuntimeError(f"No documents found in {folder}")
    return chunks
