"""Extract attributed source observations for judgments and legislation."""

import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph


class PublicLawState(TypedDict, total=False):
    family: str
    text: str
    structure: list
    observations: dict


_JUDICIAL_HEADINGS = {
    "material facts": r"facts(?: of the case)?|factual background",
    "procedural history": r"procedural history|background and proceedings",
    "legal issues": r"issues(?: for determination)?|questions presented",
    "appellant submissions": r"(?:appellant|petitioner)(?:'s|’s)? (?:arguments|submissions)",
    "respondent submissions": r"respondent(?:'s|’s)? (?:arguments|submissions)",
    "court reasoning": r"analysis(?: and reasoning)?|discussion(?: and findings)?|reasons",
}
_JUDICIAL_SIGNALS = {
    "procedural history": r"(?:the present appeal is directed against|the lower court|the trial court|the impugned (?:judgment|order))\b",
    "appellant submissions": r"(?:learned counsel for the (?:appellant|petitioner)|(?:the )?(?:appellant|petitioner))\b.{0,140}\b(?:argued|submitted|contended)\b",
    "respondent submissions": r"(?:learned counsel for the respondent|(?:the )?respondent)\b.{0,140}\b(?:argued|submitted|contended)\b",
    "statutory references": r"\b(?:sections?|articles?)\s+\d+[a-z]?(?:\([^)]{1,14}\))?",
    "precedent references": r"\b(?:\d{4}\s+INSC\s+\d+|\(\d{4}\)\s+\d+\s+SCC\s+\d+)\b",
    "court reasoning": r"(?:we (?:find|consider|hold|are of the view)|in our (?:view|opinion))\b",
}
_STATUTORY_SIGNALS = {
    "commencement": r"\b(?:shall come into force|shall commence|commencement date)\b",
    "applicability": r"\b(?:shall apply to|applies to|shall extend to|extends to)\b",
    "definitions": r"\b(?:definitions?|unless the context otherwise requires)\b",
    "statutory duties": r"\b(?:shall|must)\s+(?!not\b)(?:keep|record|register|file|submit|provide|publish|notify|pay|maintain|report)\b",
    "prohibitions": r"\b(?:no person shall|shall not|must not|is prohibited)\b",
    "rights and powers": r"\b(?:is entitled to|has the right to|the authority may|the government may)\b",
    "exceptions": r"\b(?:provided that|except where|unless|does not apply)\b",
    "penalties": r"\b(?:liable to a fine|punishable|penalty|imprisonment)\b",
    "enforcement": r"\b(?:enforcing authority|inspectors? may|authority may|authorized officer|regulator)\b",
    "amendment references": r"\b(?:is hereby amended|shall be substituted|amendment of)\b",
    "transitional provisions": r"\b(?:transitional provision|saving provision|notwithstanding the repeal)\b",
}
_LITIGATION_SIGNALS = {
    "sender_counsel": r"(?:under instructions from|on behalf of my client|learned advocate|counsel for|issued by)\b",
    "recipient_noticee": r"(?i)^\s*(?:to,?|dear sir|noticee|opposite party|respondent)\b",
    "claims_and_allegations": r"\b(?:failed to|breach(?:ed)?|default(?:ed)?|infringed|alleged|cause of action|grievance|dispute)\b",
    "requested_relief": r"\b(?:hereby call upon|demands?|prays? that|relief sought|cease and desist|pay\s+(?:the\s+)?sum)\b",
    "response_deadlines": r"\bwithin\s+\d+\s+(?:calendar\s+|working\s+)?days\b|\bwithin\s+(?:a|one)\s+(?:week|month|fortnight)\b",
    "statutory_references": r"\b(?:under\s+)?(?:sections?|articles?|order\s+[ivx\d]+|act,?\s*\d{4})\s*\d*[a-z]?(?:\([^)]{1,14}\))?",
}
_ATTRIBUTION = re.compile(
    r"\b(?:counsel|appellant|petitioner|respondent)\b.{0,100}\b(?:argued|submitted|contended)\b"
    r"|\b(?:quoted|in that case|in the cited case|had held|trial court|high court)\b",
    re.I,
)


def _field_spans(state, signals, headings=None):
    fields = {}
    text = state["text"]
    active_heading = None
    for unit in state["structure"]:
        between = text[max(0, unit.char_start - 640):unit.char_start].rsplit("\n", 4)
        if headings:
            preceding = [line.strip().rstrip(":") for line in between[:-1] if line.strip()]
            if preceding:
                heading = next((key for key, pattern in headings.items()
                                if re.fullmatch(pattern, preceding[-1], re.I)), None)
                active_heading = heading or active_heading
        body = " ".join(unit.original_text.split())
        selected = {key for key, pattern in signals.items() if re.search(pattern, body, re.I)}
        if "prohibitions" in selected:
            selected.discard("statutory duties")
        if active_heading:
            selected.add(active_heading)
        if headings and _ATTRIBUTION.search(body):
            selected.discard("court reasoning")
        for key in sorted(selected):
            fields.setdefault(key, []).append((unit.char_start, unit.char_end))
    return fields


def judicial_agent(state):
    return {"observations": _field_spans(state, _JUDICIAL_SIGNALS, _JUDICIAL_HEADINGS)}


def statutory_agent(state):
    return {"observations": _field_spans(state, _STATUTORY_SIGNALS)}


def litigation_agent(state):
    return {"observations": _field_spans(state, _LITIGATION_SIGNALS)}


def _route(state):
    return {
        "judicial": "judicial_agent",
        "legislative": "statutory_agent",
        "litigation": "litigation_agent",
    }.get(state["family"], END)


_graph = StateGraph(PublicLawState)
_graph.add_node("judicial_agent", judicial_agent)
_graph.add_node("statutory_agent", statutory_agent)
_graph.add_node("litigation_agent", litigation_agent)
_graph.add_conditional_edges(START, _route, ["judicial_agent", "statutory_agent", "litigation_agent", END])
_graph.add_edge("judicial_agent", END)
_graph.add_edge("statutory_agent", END)
_graph.add_edge("litigation_agent", END)
public_law_graph = _graph.compile()


def analyze_public_law(family, text, structure):
    return public_law_graph.invoke({"family": family, "text": text, "structure": structure}).get("observations", {})
