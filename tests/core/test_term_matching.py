from ultron.core.rules import term_matching
from ultron.core.rules.term_matching import contains_term, extract_matching_evidence, find_terms, normalize_text


def test_normalization_and_word_boundaries():
    assert normalize_text("ESPAÑA") == "espana"
    assert contains_term("Sr. Engineer in España", "sr.")
    assert contains_term("Remote EU", "remote eu")
    assert not contains_term("facet storage Leuven", "cet")
    assert not contains_term("facet storage Leuven", "rag")
    assert not contains_term("facet storage Leuven", "eu")
    assert not contains_term("text", " ")
    assert find_terms("España, On-Site, remote EU", ["espana", "on-site", "espana", "remote eu", ""]) == [
        "espana",
        "on-site",
        "remote eu",
    ]
    assert find_terms("", ["remote"]) == []


def test_evidence_uses_first_matching_sentence_and_limits_length():
    assert extract_matching_evidence("No match. On-site in España.", ["onsite", "espana"]) == "On-site in España."
    assert extract_matching_evidence("Storage in Leuven.", ["rag", "eu"]) == ""
    assert len(extract_matching_evidence("Remote " + "x" * 400, ["remote"])) == 280


def test_long_sentence_window_contains_the_actual_match():
    for term, source in (("remote", "Remote"), ("espana", "España"), ("cafe", "cafe\u0301")):
        sentence = "x" * 310 + " " + source + " " + "z" * 310
        evidence = extract_matching_evidence(sentence, [term])
        assert len(evidence) <= 280
        assert contains_term(evidence, term)
        assert evidence in sentence
    oversized = "x" * 281
    sentence = oversized + " remote"
    assert contains_term(extract_matching_evidence(sentence, [oversized, "remote"]), "remote")
    sentence = "e" + "\u0301" * 281 + " e"
    assert extract_matching_evidence(sentence, ["e"]).endswith(" e")


def test_find_terms_normalizes_the_input_only_once(monkeypatch):
    text = "Unrelated accented España text " * 1000
    normalize = term_matching.normalize_text
    calls = []

    def record(value):
        calls.append(value)
        return normalize(value)

    monkeypatch.setattr(term_matching, "normalize_text", record)
    assert find_terms(text, ["espana", "missing", "espana"]) == ["espana"]
    assert calls.count(text) == 1


def _fit_signals(specialties, text):
    from types import SimpleNamespace

    from ultron.core.decision.heuristics import HeuristicEvaluator

    evaluator = HeuristicEvaluator(SimpleNamespace(evaluation_profile=SimpleNamespace(specialties=specialties)))
    return evaluator._fit_signals(text)


def test_fit_signals_match_whole_terms_only():
    assert _fit_signals(["AWS", "iOS", "CSS", "Go", "R"], "process and good practices") == []


def test_fit_signals_allow_one_plural_s():
    assert _fit_signals(["LLMs", "Agent", "CSS", "Go"], "Build LLM agents with CSS in Go.") == ["LLMs", "Agent", "CSS"]


def test_fit_signals_keep_eval_and_multilingual_plural_matches():
    assert _fit_signals(["eval", "agents"], "Own model evaluation with agentes.") == ["eval", "agents"]
    assert _fit_signals(["eval", "RAG"], "Retrieval and model storage.") == []


def test_fit_signals_ignore_unrelated_specialty_prefixes():
    specialties = ["Scala", "Java", "Ruby", "Spark"]
    assert _fit_signals(specialties, "Build scalable JavaScript projects with RubyGems and sparkling visuals.") == []
    assert _fit_signals(specialties, "Use Scala, Java, Ruby and Spark in production.") == specialties[:3]
    assert _fit_signals(["Spark"], "Use Spark in production.") == ["Spark"]


def test_fit_signals_accept_explicit_eval_forms_and_regular_plurals():
    specialties = ["eval", "agents", "pipeline"]
    assert _fit_signals(specialties, "Evaluating interactive agentes and maintaining two pipelines.") == specialties
    assert _fit_signals(["eval"], "Evaluaci\u00f3n y evaluaciones de modelos.") == ["eval"]
    assert _fit_signals(["eval"], "This operation is not equivalent to previous work.") == []


def test_catalog_literals_retain_unicode_folding_and_word_boundaries():
    # NFKD can produce ASCII, combining characters, or other scripts. Repeated terms keep their first position.
    text = "Ｃ＋＋, Équipe technique, אָב, Київ, 工程師. engineering, engine! r&d"
    terms = ["C++", "EQUIPE", "אב", "Київ", "工程", "engine", "R&D", "C++", "F#", "."]
    assert find_terms(text, terms) == ["C++", "EQUIPE", "אב", "Київ", "engine", "R&D"]
    assert contains_term(text, "工程師")
    assert not contains_term(text, "engineer")
    assert normalize_text("ＦｉｎＡＮＣＥ") == "finance"
