"""
Brazil: the National Health Surveillance Agency (ANVISA). Every active ingredient allowed in pesticides and household
insecticides ("saneantes desinfestantes") has a monograph; the monograph says whether household use is authorised
("Emprego domissanitário: autorizado") and at what concentration per product form.

  - authorised monographs, listed by letter, each linking to its PDF
  - excluded monographs (ingredients taken off the list)

Names are in Portuguese (Cipermetrina, Ácido Bórico); the ingredient's aliases carry them. Skin-applied insect
repellents (e.g. DEET) are regulated as cosmetics in Brazil, so they have no pesticide monograph.
"""
import html
import re
from typing import Optional

from app.regulatory.ingredients import strengths
from app.regulatory.ingredients.names import find, norm
from app.regulatory.ingredients.sources.base import Document, Evidence, Finding, fetch, pdf_text
from app.news.http_client import fetch_with_fallback

SITE = "https://www.gov.br"
AUTHORISED = f"{SITE}/anvisa/pt-br/setorregulado/regularizacao/agrotoxicos/monografias/monografias-autorizadas-por-letra"
EXCLUDED = f"{SITE}/anvisa/pt-br/setorregulado/regularizacao/agrotoxicos/monografias/monografias-excluidas-por-letra"

COUNTRY = {"code": "BR", "name": "Brazil", "authority": "ANVISA",
           "register": "Monographs of authorised active ingredients (incl. household use)", "url": AUTHORISED}

MAX_MONOGRAPHS = 3   # per ingredient (e.g. Azadiractina and Azadirachta indica for neem)


def _index(page: str) -> list[dict]:
    """[{code, name, url}] from a monograph index page ("A08 - Aletrina")."""
    rows = []
    for href, label in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", label)).split())
        m = re.match(r"^([A-Z])\s?(\d+)\s*[-–]\s*(.+)$", text)
        if m:
            rows.append({"code": f"{m.group(1)}{m.group(2)}", "name": m.group(3).strip(),
                         "url": href if href.startswith("http") else SITE + href})
    return rows


def _modified(page: str) -> Optional[str]:
    m = re.search(r"Modificado em\s*(\d{2})/(\d{2})/(\d{4})", page)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


class BrazilSource:
    country = COUNTRY

    def __init__(self) -> None:
        self.authorised: list[dict] = []
        self.excluded: list[dict] = []

    async def load(self) -> list[Document]:
        authorised, _ = await fetch_with_fallback(AUTHORISED)
        excluded, _ = await fetch_with_fallback(EXCLUDED)
        self.authorised, self.excluded = _index(authorised.text), _index(excluded.text)
        if len(self.authorised) < 100:
            raise RuntimeError(f"Only {len(self.authorised)} monographs found on the ANVISA page (the layout may have changed)")
        return [Document("ANVISA: authorised monographs", AUTHORISED, _modified(authorised.text)),
                Document("ANVISA: excluded monographs", EXCLUDED, _modified(excluded.text))]

    async def check(self, name: str, aliases: list[str], cas: Optional[list[str]] = None) -> Finding:
        def hits(rows: list[dict]) -> list[tuple[dict, str]]:
            out = []
            for r in rows:
                alias = next((a for a in aliases if find(norm(r["name"]), a) is not None), None)
                if alias:
                    out.append((r, alias))
            return out

        authorised, excluded = hits(self.authorised), hits(self.excluded)
        if not authorised and not excluded:
            note = "Not in ANVISA's pesticide monographs"
            if norm(name) == "deet" or "repell" in name.lower():
                note += " (skin-applied repellents are regulated as cosmetics in Brazil)"
            return Finding("not_listed", note)

        evidence, monographs, household_ok, rows = [], [], False, []
        for row, _ in authorised[:MAX_MONOGRAPHS]:
            info = {"code": row["code"], "name": row["name"], "url": row["url"], "household": None, "cas": None}
            try:
                data, _, _ = await fetch(row["url"])
                text = await pdf_text(data)
            except Exception as error:  # noqa: BLE001 -- the index entry alone still shows it is authorised
                evidence.append(Evidence(f"{row['code']} {row['name']}: authorised monograph (the PDF could not be read: {error})",
                                         "Authorised monographs", row["url"]))
                monographs.append(info)
                continue
            m_cas = re.search(r"N[º°o]\s*CAS\s*:?\s*([\d-]{5,})", text)
            info["cas"] = m_cas.group(1) if m_cas else None
            clause = household_clause(text)
            if clause is not None:
                info["household"] = not re.match(r"n[ãa]o\s+autorizad", clause, re.I)
                info["clause"] = clause[:3000]
                household_ok = household_ok or info["household"]
                if info["household"]:
                    rows += [{**r, "url": row["url"]} for r in limits(clause)]
                evidence.append(Evidence(f"{row['code']} {row['name']}. Emprego domissanitário: {clause[:560]}",
                                         "Monograph, household use", row["url"]))
            else:
                classe = re.search(r"Classe\s*:?\s*([A-Za-zçãéí ,/]+?)\s+[a-z]\)", text)
                evidence.append(Evidence(f"{row['code']} {row['name']}: authorised; the monograph sets no household use"
                                         + (f" (class: {classe.group(1).strip()})" if classe else ""), "Monograph", row["url"]))
            monographs.append(info)
        for row, _ in excluded:
            evidence.append(Evidence(f"{row['code']} {row['name']}: monograph excluded", "Excluded monographs", row["url"]))

        matched = sorted({a for _, a in authorised + excluded})
        details = {"monographs": monographs, "excluded": [r["code"] + " " + r["name"] for r, _ in excluded]}
        strength = strengths.summary(
            rows, "legal_limit",
            "Maximum concentrations set by ANVISA's monograph for household use (domissanitário), per product form and "
            "who may sell or apply it. 'Retail' is sale to the public.")
        if household_ok:
            return Finding("approved", "Monograph authorises household use (domissanitário)", True, evidence, details, matched,
                           rows, strength)
        if authorised:
            return Finding("approved_other", "Authorised monograph, but household use is not authorised", False, evidence, details,
                           matched, [], strengths.summary([], "legal_limit"))
        return Finding("not_approved", "Monograph excluded by ANVISA", False, evidence, details, matched)


# The household clause ends where the monograph's next lettered item ("n) Uso como Preservante…") or its list of
# legal acts ("Resolução-RE nº…") begins.
_CLAUSE_END = re.compile(r"\s[a-z]\)\s+[A-ZÁÉÍÓÚ]|Resolu[çc][ãa]o-RE|Instru[çc][ãa]o Normativa|\bA\d+\.\d+\s*[–-]|Obs\.?:")


def household_clause(text: str) -> Optional[str]:
    """The words after "Emprego domissanitário:", up to the end of that item; None when the monograph has none."""
    m = re.search(r"[Ee]mprego\s+domissanit[áa]rio\s*:?\s*", text)
    if not m:
        return None
    rest = " ".join(text[m.end(): m.end() + 6000].split())
    end = _CLAUSE_END.search(rest)
    return rest[: end.start()].strip() if end else rest[:3000]


_AUDIENCES = [
    (r"venda livre|venda direta ao consumidor", "Retail"),
    (r"entidades? especializadas?\s+e\s+campanhas? de sa[úu]de p[úu]blica", "Pest control operators / public health"),
    (r"entidades? especializadas?|empresas? especializadas?", "Pest control operators"),
    (r"campanhas? de sa[úu]de p[úu]blica", "Public health campaigns"),
    (r"jardinagem amadora", "Home gardening"),
]
_LIMIT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(%\s*(?:p\s*/\s*[pv]|g\s*/\s*m2)?|mg\s*/\s*u(?:n(?:idade)?)?\b|g\s*/\s*(?:L|unidade|un)\b)", re.I)
_FILLER = re.compile(
    r"autorizado conforme (?:abaixo )?indicado|o (?:princ[íi]pio|ingrediente) ativo ser[áa] empregado obedecidas as seguintes "
    r"condi[çc][õo]es e concentra[çc][õo]es m[áa]ximas|modalidade de emprego[^:]*:|tipo de formula[çc][ãa]o|forma de apresenta[çc][ãa]o"
    r"|\(?dilui[çc][ãa]o de uso\)?|concentra[çc][ãa]o m[áa]xima permitida|concentra[çc][ãa]o|embalagem|\(\*\)|\*|\.{2,}"
    r"|\b[IVX]+\s*[-–.]\s|\b\d+(?:\.\d+)*\s*[-–.]?\s"
    r"|(?<![A-Za-z])[:;.,](?![A-Za-z])", re.I)


def limits(clause: str) -> list[dict]:
    """Each "form … maximum" pair in a household clause, with who it applies to.

    "1 - Venda livre: 1.1. Líquidos e aerosóis 1.1.1. Concentração máxima permitida ..... 0,6% p/p 1.2. Repelente
    líquido … 0,88% p/p" -> Retail / Liquid / aerosol 0.6% w/w, Retail / Liquid vaporizer 0.88% w/w."""
    out, audience, fmt, last = [], None, None, 0
    for m in _LIMIT.finditer(clause):
        between = clause[last: m.start()]
        last = m.end()
        # The audience named last before this figure applies (the longest name when two end together).
        hits = [(h.end(), len(h.group(0)), who) for pattern, who in _AUDIENCES for h in re.finditer(pattern, between, re.I)]
        if hits:
            audience = max(hits)[2]
        for pattern, _ in _AUDIENCES:
            between = re.sub(pattern, " ", between, flags=re.I)
        words = " ".join(_FILLER.sub(" ", between).split()).strip(" -–")
        if words and re.search(r"[A-Za-zÀ-ú]{2}", words):
            # The form is named just before its figure; a long sentence in between keeps only its last words, and
            # is named from all of it when those words name no form.
            tail = words if len(words) <= 80 else words[-80:].split(" ", 1)[-1]
            fmt = (strengths.format_name(tail) or strengths.format_name(words) or tail.capitalize(), tail)
        if not fmt:
            continue
        unit_text = re.sub(r"\s+", "", m.group(2).lower())
        value = strengths.to_number(m.group(1))
        if unit_text.startswith("%"):
            basis = "w/v" if "p/v" in unit_text else "w/w" if "p/p" in unit_text else None
            unit = "g/m2" if "g/m2" in unit_text else "%"
        elif unit_text.startswith("mg"):
            unit, basis = "mg/unit", None
        elif unit_text == "g/l":
            value, basis = strengths.to_percent(value, "g/L")
            unit = "%"
        else:
            unit, basis = "g/unit", None
        retail = audience == "Retail"
        out.append(strengths.row(fmt[0], value, unit, basis, audience=audience or "Not stated",
                                 household=retail, original=f"{fmt[1]} {m.group(0)}"))
    return out
