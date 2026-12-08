"""Knowledge Hub hybrid search: merging word and meaning results, one file not taking every slot, context."""
from app.services import embeddings, knowledge


def row(id_, doc="a", idx=0, content="x"):
    return {"id": id_, "document_id": doc, "idx": idx, "page": 1, "content": content, "filename": f"{doc}.pdf"}


class TestFuse:
    def test_chunk_high_in_both_lists_wins(self):
        keyword = [row(1), row(2), row(3)]
        meaning = [row(3), row(4), row(1)]
        assert [r["id"] for r in knowledge.fuse(keyword, meaning)][:2] == [1, 3]

    def test_meaning_only_results_are_kept(self):
        assert [r["id"] for r in knowledge.fuse([], [row(7), row(8)])] == [7, 8]


class TestPick:
    def test_at_most_three_from_one_file(self):
        ranked = [row(i, "a") for i in range(5)] + [row(10, "b"), row(11, "c")]
        got = knowledge.pick(ranked, 5)
        assert [r["id"] for r in got] == [0, 1, 2, 10, 11]

    def test_one_file_fills_every_slot_when_nothing_else_matches(self):
        ranked = [row(i, "a") for i in range(10)]
        assert len(knowledge.pick(ranked, 8)) == 8


class TestNeighbours:
    def test_top_hits_get_the_chunks_around_them(self):
        hits = [row(1, "a", 5, "HIT")]
        got = knowledge.with_neighbours(hits, {("a", 4): "BEFORE", ("a", 6): "AFTER"})
        assert got[0]["content"] == "BEFORE\n…\nHIT\n…\nAFTER"

    def test_a_neighbour_that_is_a_hit_is_not_repeated(self):
        hits = [row(1, "a", 5, "FIVE"), row(2, "a", 6, "SIX")]
        got = knowledge.with_neighbours(hits, {("a", 6): "SIX", ("a", 5): "FIVE"})
        assert got[0]["content"] == "FIVE" and got[1]["content"] == "SIX"

    def test_budget_limits_the_excerpts(self):
        hits = [row(i, "a", i * 10, "y" * 500) for i in range(5)]
        got = knowledge.with_neighbours(hits, {}, budget=1200)
        assert len(got) == 2


def test_model_citations_become_plain():
    text = "Gel bait works best【S1†L13-L16】【S5†L1-L4】 and [S2] stays."
    assert knowledge.tidy_citations(text) == "Gel bait works best[S1][S5] and [S2] stays."


def test_vector_text_form():
    assert embeddings.to_pg([0.5, -0.25]) == "[0.500000,-0.250000]"
    assert embeddings.to_pg(None) is None
