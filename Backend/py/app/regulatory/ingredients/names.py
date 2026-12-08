"""
Ingredient names: reading them from product records, the names each register uses for them, and matching a name
inside register text without mixing up related substances.

  split_ingredients  "Citronella Oil\\nNeem Oil: 2%"  -> ["Citronella Oil", "Neem Oil"]
  canonical          "D-Trans Allethrin:" -> "D-trans Allethrin" (a known ingredient's preferred name)
  KNOWN              preferred name -> other names used by registers (English, Portuguese for Brazil, EPA's names)
  find               where a name occurs in a text, as a whole name and not as part of another substance
"""
import re
import unicodedata
from typing import Optional

# Names registers use for the ingredients in the product library. Brazil's ANVISA writes Portuguese names
# (Cipermetrina, Imiprotrim, Ácido Bórico); the US EPA writes "Oil of citronella". CAS numbers are those printed
# in the official sources (HSE list, ANVISA monographs, US 40 CFR 152.25(f)).
KNOWN: dict[str, dict] = {
    "Transfluthrin": {"aliases": ["transflutrina"], "cas": ["118712-89-3"], "kind": "synthetic"},
    "Metofluthrin": {"aliases": ["metoflutrina"], "kind": "synthetic"},
    "Allethrin": {"aliases": ["aletrina"], "cas": ["584-79-2"], "kind": "synthetic"},
    "D-trans Allethrin": {"aliases": ["d trans allethrin", "bioallethrin", "bioaletrina"], "kind": "synthetic"},
    "Prallethrin": {"aliases": ["praletrina"], "kind": "synthetic"},
    "Imiprothrin": {"aliases": ["imiprotrim", "imiprotrina"], "kind": "synthetic"},
    "Cypermethrin": {"aliases": ["cipermetrina"], "cas": ["52315-07-8"], "kind": "synthetic"},
    "Permethrin": {"aliases": ["permetrina"], "kind": "synthetic"},
    "Lambda-cyhalothrin": {"aliases": ["lambda cyhalothrin", "lambdacyhalothrin", "lambda cialotrina"], "kind": "synthetic"},
    "Fipronil": {"aliases": [], "kind": "synthetic"},
    "Imidacloprid": {"aliases": ["imidacloprido"], "kind": "synthetic"},
    "Boric Acid": {"aliases": ["acido borico"], "cas": ["10043-35-3"], "kind": "inorganic"},
    "DEET": {"aliases": ["n n diethyl meta toluamide", "n n diethyl m toluamide", "diethyltoluamide",
                         "diethyl toluamide", "diethyl m toluamide"], "cas": ["134-62-3"], "kind": "repellent"},
    "Citronella Oil": {"aliases": ["oil of citronella", "citronella"], "cas": ["8000-29-1"], "kind": "plant oil"},
    "Lemongrass Oil": {"aliases": ["oil of lemongrass", "lemongrass"], "cas": ["8007-02-1"], "kind": "plant oil"},
    "Eucalyptus Oil": {"aliases": ["oil of eucalyptus", "eucalyptus globulus"], "kind": "plant oil"},
    # The EU biocides list calls neem "Margosa extract … of Azadirachata indica" (sic).
    "Neem Oil": {"aliases": ["neem", "cold pressed neem oil", "clarified hydrophobic neem oil", "azadirachtin",
                             "azadiractina", "azadirachta indica", "azadirachata indica", "margosa"], "kind": "plant oil"},
}

# Words patent searches use for each ingredient: English names only (patent titles and abstracts are searched in
# English), as written in patents. An ingredient not listed here is searched by its own name.
PATENT_TERMS: dict[str, list[str]] = {
    "Transfluthrin": ["transfluthrin"],
    "Metofluthrin": ["metofluthrin"],
    "Allethrin": ["allethrin"],
    "D-trans Allethrin": ["d-trans allethrin", "bioallethrin", "d-allethrin"],
    "Prallethrin": ["prallethrin"],
    "Imiprothrin": ["imiprothrin"],
    "Cypermethrin": ["cypermethrin"],
    "Permethrin": ["permethrin"],
    "Lambda-cyhalothrin": ["lambda-cyhalothrin", "lambda cyhalothrin"],
    "Fipronil": ["fipronil"],
    "Imidacloprid": ["imidacloprid"],
    "Boric Acid": ["boric acid"],
    "DEET": ["DEET", "diethyltoluamide", "diethyl toluamide"],
    "Citronella Oil": ["citronella"],
    "Lemongrass Oil": ["lemongrass", "lemon grass"],
    "Eucalyptus Oil": ["eucalyptus"],
    "Neem Oil": ["neem", "azadirachtin", "azadirachta indica"],
}

# Text in a product's active-ingredient field that is not an ingredient name ("one", "N/A", "see label").
_NOT_NAMES = {"one", "two", "none", "nil", "na", "n a", "not available", "not mentioned", "not specified", "unknown",
              "other", "others", "various", "see label", "as per label", "proprietary", "natural", "herbal", "active",
              "actives", "ingredient", "ingredients"}

# A word in front of a name that makes it a different substance: alpha-cypermethrin is not cypermethrin,
# d-trans allethrin and S-bioallethrin are not allethrin.
_ISOMER_WORDS = {"alpha", "alfa", "beta", "zeta", "theta", "lambda", "gamma", "gama", "tau", "d", "s", "l", "r", "bio",
                 "es", "cis", "trans", "dihydro", "esfen"}


_GREEK = {"α": " alpha ", "β": " beta ", "γ": " gamma ", "δ": " delta ", "ζ": " zeta ", "θ": " theta ",
          "λ": " lambda ", "τ": " tau "}


def norm(text: str) -> str:
    """Lower case without accents, Greek letters spelled out (α-cypermethrin is alpha-cypermethrin), anything but
    letters and digits as one space."""
    text = "".join(_GREEK.get(ch, ch) for ch in (text or ""))
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", plain.lower()).split())


_BY_NAME = {norm(n): n for n in KNOWN} | {norm(a): n for n, info in KNOWN.items() for a in info["aliases"]}


def canonical(name: str) -> str:
    """The preferred spelling of a known ingredient; other names tidied ("lemon grass oil" stays as written)."""
    key = norm(name)
    if key in _BY_NAME:
        return _BY_NAME[key]
    return " ".join(w if w.isupper() and len(w) <= 5 else w.capitalize() for w in re.split(r"\s+", name.strip()))


def split_ingredients(raw) -> list[str]:
    """The ingredient names in a product's `active_ingredient` (a list, or text with one name per line or comma)."""
    parts = raw if isinstance(raw, list) else re.split(r"[\n,;+/&]|\band\b", str(raw or ""), flags=re.I)
    names = []
    for part in parts:
        text = re.sub(r"\(.*?\)", " ", str(part))
        text = re.sub(r"\ba\.\s?i\.?(?=\s|$)|\bactive ingredients?\s*:?", " ", text, flags=re.I)  # "Bromadiolone a.i. 0.005%"
        text = re.sub(r"[\d.]+\s*(%|w/w|w/v|mg|g\b).*", " ", text, flags=re.I)  # "Transfluthrin 1.6% w/v" -> name
        text = re.sub(r"[:\-–]+\s*$", "", " ".join(text.split())).strip(" -:.")
        if len(text) >= 3 and re.search(r"[a-zA-Z]{3}", text) and norm(text) not in _NOT_NAMES:
            names.append(canonical(text))
    return list(dict.fromkeys(names))


def patent_terms(name: str) -> list[str]:
    """The words a patent search uses for an ingredient."""
    return PATENT_TERMS.get(name) or [name]


def locate(text: str, alias: str) -> Optional[re.Match]:
    """Where `alias` (normalised) occurs in raw `text`, spelled with any separators ("Lambda-cyhalothrin",
    "lambda cyhalothrin"), as a whole name and not after an isomer word."""
    words = alias.split()
    pattern = r"(?<![A-Za-z0-9])" + r"[\s\-‐–,.]*".join(re.escape(w) for w in words) + r"(?![A-Za-z0-9])"
    starts_with_isomer = words[0] in _ISOMER_WORDS
    for m in re.finditer(pattern, text, re.I):
        before = norm(text[:m.start()]).split()
        if before and before[-1] in _ISOMER_WORDS and not starts_with_isomer:
            continue
        return m
    return None


def aliases_of(name: str, extra: Optional[list[str]] = None) -> list[str]:
    """Every name to look for: the ingredient's own, the known register names, and any added by hand."""
    names = [name, *KNOWN.get(name, {}).get("aliases", []), *(extra or [])]
    return [a for a in dict.fromkeys(norm(n) for n in names) if len(a) >= 4]


def find(text_norm: str, alias: str) -> Optional[int]:
    """Where `alias` (normalised) occurs in `text_norm` as a whole name, or None. A match right after an isomer
    word ("alpha cypermethrin", "d trans allethrin") is a different substance and does not count, unless the
    alias itself starts with such a word."""
    alias_starts_with_isomer = alias.split(" ", 1)[0] in _ISOMER_WORDS
    for m in re.finditer(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", text_norm):
        before = text_norm[:m.start()].split()
        if before and before[-1] in _ISOMER_WORDS and not alias_starts_with_isomer:
            continue
        return m.start()
    return None


def matches(text: str, aliases: list[str]) -> Optional[str]:
    """The first alias found in `text`, or None."""
    t = norm(text)
    for alias in aliases:
        if find(t, alias) is not None:
            return alias
    return None
