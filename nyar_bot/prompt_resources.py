"""Shared, standard-library-only access to bundled prompt resources."""
from pathlib import Path
from string import Template


PROMPT_ROOT = Path(__file__).resolve().parents[1] / "resources" / "prompts"


def read_prompt(name: str) -> str:
    path = (PROMPT_ROOT / name).resolve()
    if not path.is_relative_to(PROMPT_ROOT.resolve()) or path.suffix != ".md":
        raise ValueError("invalid bundled prompt resource")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("bundled prompt resource is empty")
    return text


def render_prompt(name: str, **values: str) -> str:
    # Substitution is single-pass: user text cannot introduce another placeholder.
    return Template(read_prompt(name)).substitute(values)
