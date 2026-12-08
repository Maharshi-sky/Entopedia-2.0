"""
Topic news: Google News searched by subject (household pests, the diseases insects carry, insecticides,
entomology research) as well as by brand. Crop and farm pests are left out on purpose.

Each topic has
  query     the Google News search (OR groups and -exclusions are Google syntax)
  pattern   a headline is about the topic only if it matches; anything else Google returned is dropped
  default   the category a headline gets when no category word matches (see topic_category)

A headline about crops or farming is dropped whatever the topic (CROP).
"""
import re
from dataclasses import dataclass

# Left out of every search, and any headline that still mentions them is dropped.
_CROP_EXCLUDE = "-crop -crops -farmers -farm -locust -armyworm -agriculture"
CROP = re.compile(
    r"\b(crops?|farmers?|farms?|farming|agri\w*|locusts?|armyworms?|bollworms?|paddy|kharif|rabi|harvest\w*|"
    r"orchards?|aphids?|whitefl(y|ies)|stem borer|cotton|wheat|rice|maize|sugarcane|soybean|horticultur\w*)\b",
    re.I,
)


@dataclass(frozen=True)
class Topic:
    name: str
    query: str
    pattern: str
    default: str = "other"

    def matches(self, title: str) -> bool:
        return bool(re.search(rf"\b({self.pattern})\b", title, re.I))


TOPICS: list[Topic] = [
    Topic("Mosquitoes", f"mosquito OR mosquitoes {_CROP_EXCLUDE}", r"mosquito(e?s)?|aedes|anopheles|culex"),
    Topic("Cockroaches", "cockroach OR cockroaches", r"cockroach(es)?|roach(es)?"),
    Topic("Bed bugs", '"bed bugs" OR "bed bug" OR bedbugs', r"bed[\s-]?bugs?"),
    Topic("Termites", f"termite OR termites {_CROP_EXCLUDE}", r"termites?"),
    Topic("House flies", '"house flies" OR housefly OR houseflies OR "fly infestation" OR "fly menace"',
          r"house\s?fl(y|ies)|housefl(y|ies)|fly (infestation|menace)|flies"),
    Topic("Rodents", '"rat infestation" OR "rat menace" OR "rodent control" OR rodents',
          r"rodents?|rodenticides?|rats?|mice"),
    Topic("Ticks & fleas", '"tick bite" OR "tick-borne" OR fleas OR "flea infestation"',
          r"tick[\s-](bites?|borne)|ticks|fleas?"),
    Topic("Pest control", f'"pest control" OR "pest infestation" OR exterminator OR fumigation {_CROP_EXCLUDE}',
          r"pest[\s-]?control|pests?|infestations?|exterminators?|fumigat\w*"),
    Topic("Dengue", "dengue", r"dengue|aedes", default="public health"),
    Topic("Malaria", "malaria", r"malaria|anopheles", default="public health"),
    Topic("Other vector-borne diseases",
          'chikungunya OR zika OR "west nile" OR "lyme disease" OR "vector-borne" OR filariasis '
          'OR "japanese encephalitis" OR leishmaniasis OR "kala-azar"',
          r"chikungunya|zika|west nile|lyme|vector[\s-]borne|filaria(sis)?|encephalitis|leishmaniasis|kala[\s-]azar",
          default="public health"),
    Topic("Insecticides & repellents",
          f'insecticide OR insecticides OR "insect repellent" OR "mosquito repellent" OR larvicide {_CROP_EXCLUDE}',
          r"insecticid\w*|repellents?|larvicid\w*|pyrethroids?|bug spray|mosquito coils?|vaporis\w*|vaporiz\w*"),
    Topic("Entomology research", 'entomology OR entomologist OR entomologists OR "insect species" OR "new insect"',
          r"entomolog\w*|insects?|bugs?|beetles?|butterfl(y|ies)|moths?|wasps?|bees?|ants|mosquito(e?s)?|"
          r"termites?|cockroach(es)?|fl(y|ies)|species",
          default="research & science"),
]

TOPIC_NAMES = [t.name for t in TOPICS]


def topics_named(names: list[str] | None) -> list[Topic]:
    """The topics with these names (any case), or every topic. Unknown names raise ValueError."""
    if not names:
        return list(TOPICS)
    by_name = {t.name.lower(): t for t in TOPICS}
    unknown = [n for n in names if n.lower() not in by_name]
    if unknown:
        raise ValueError(f"Unknown topic(s): {', '.join(unknown)}. Topics: {', '.join(TOPIC_NAMES)}")
    return [by_name[n.lower()] for n in names]


def is_crop_news(title: str) -> bool:
    return bool(CROP.search(title))


# Category words, checked in this order; the first that matches gives the category (the scraper's label,
# mapped to the app's category in app/news/categories.py).
_CATEGORY_WORDS: list[tuple[str, re.Pattern]] = [
    ("regulatory & legal", re.compile(
        r"\b(ban(s|ned)?|regulat\w*|approv\w*|laws?|court|rules?|polic(y|ies)|government|govt|ministry|"
        r"cib\s?&?\s?rc|cibrc|epa|echa|guidelines?|licen[cs]\w*|registration|fined?|penalt\w*)\b", re.I)),
    ("safety & recall", re.compile(r"\b(recall\w*|poison\w*|toxic\w*|hazard\w*|unsafe|banned chemical)\b", re.I)),
    ("product launch", re.compile(r"\b(launch\w*|unveil\w*|introduc\w*|new product|rolls? out)\b", re.I)),
    ("research & science", re.compile(
        r"\b(stud(y|ies)|research\w*|scientists?|discover\w*|new species|universit(y|ies)|entomolog\w*|"
        r"genetic\w*|wolbachia|gene drive|journal|experiment\w*|lab)\b", re.I)),
    ("public health", re.compile(
        r"\b(dengue|malaria|chikungunya|zika|outbreaks?|cases|fever|vaccines?|health|hospitals?|deaths?|died|"
        r"infect\w*|virus|diseases?|lyme|encephalitis|filaria\w*|epidemic|patients?)\b", re.I)),
    ("business & financial", re.compile(
        r"\b(market|revenue|sales|profit|acqui\w*|invest\w*|shares?|company|startup|funding|ipo)\b", re.I)),
]

TOPIC_CATEGORIES = [
    "public health", "research & science", "regulatory & legal", "safety & recall", "product launch",
    "business & financial", "other",
]


def topic_category(topic: Topic, title: str) -> str:
    for category, pattern in _CATEGORY_WORDS:
        if pattern.search(title):
            return category
    return topic.default
