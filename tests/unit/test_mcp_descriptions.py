"""The texts an agent reads from the MCP server are English.

Agents choose and call the tools by these texts alone: the server instructions, the description of every tool, the
description of every parameter in the input schemas, and the prompts (their description and their text). The tests
take them from the server as it is built for the application, not from a copy, and look for German in three ways:

- the detection of the repository hygiene check (scripts/check_clean.py) and a plain search for German letters;
- a single German function word: the hygiene check needs two of them in a line, because some of them are also
  short names in code; in prose for agents none of them has a place, so one is enough (a German sentence of three
  words with one article passes the hygiene check, but not this one);
- English by its words: every sentence of four words or more (without what is quoted or in brackets: names, JSON,
  examples) has at least one of the common English words in ENGLISH, or else consists of words that the English
  sentences of these texts use. German without umlauts, without a listed German word, and without a German word
  ending fails both (test_the_detection_recognizes_german has examples, spelled backwards).

  ENGLISH leaves out the words that are German as well (AMBIGUOUS: in, an, so, ...): a German sentence whose only
  such word is "in" is not English by it. The words of the texts (`_vocabulary`: those of every sentence with a word
  of ENGLISH) let short English sentences without a function word pass, such as "Returns id, name, size.": terse
  sentences repeat the terms of the other descriptions, while German slipped into a text brings words that no English
  sentence there uses. A terse sentence with a word of its own fails and is worded as a full sentence instead.
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from typing import Annotated

from pydantic import Field

import check_clean
from manypens.core.apikeys import KEY_ROLES
from manypens.draw import mcp_tools as mcp_server

TOOLS = {"draw_get_guide", "draw_list_boards", "draw_read_board", "draw_create_elements", "draw_update_elements",
         "draw_delete_elements", "draw_render_png", "draw_create_board", "draw_rename_board", "draw_copy_board",
         "draw_move_board", "draw_upload_image", "draw_create_read_link", "draw_list_read_links",
         "draw_revoke_read_link", "draw_create_mermaid", "draw_list_suggestions",
         "draw_withdraw_suggestion", "draw_list_tabs", "draw_create_tab", "draw_rename_tab",
         "draw_delete_tab"}
PROMPTS = {"draw_guide"}
GERMAN_RULES = {check_clean.RULE_GERMAN_CHARS, check_clean.RULE_GERMAN_WORDS}
# The umlauts and the sharp s, lower and upper case, by code point: this file itself stays free of them.
GERMAN_LETTERS = re.compile("[" + "".join(map(chr, (0xE4, 0xF6, 0xFC, 0xC4, 0xD6, 0xDC, 0xDF, 0x1E9E))) + "]")
# The German words the hygiene check counts only in pairs (scripts/check_clean.py), taken from there so that this file
# stays free of German.
GERMAN_FUNCTION_WORDS = check_clean.ambiguous_german_words()
# Common English function words: an English sentence of four words or more has at least one of them.
ENGLISH = frozenset("""
    a an the of to in on at by for with from as is are be been was were has have had and or not no nor if it its
    this that these those than then per each every all any only also after before into onto without within more less
    same other can may must one both but so when where which who how what you your
""".split())
# English words that are German words as well: they do not make a sentence English.
AMBIGUOUS = frozenset("in an so was also per".split())
ENGLISH_ONLY = ENGLISH - AMBIGUOUS
SENTENCE_MIN_WORDS = 4


def _server():
    """The server with its tools; listing them needs neither the database nor the realtime hub."""
    return mcp_server.build(SimpleNamespace(version="0.0.0", state=SimpleNamespace()))


def _tools() -> list:
    return asyncio.run(_server().list_tools())


def _descriptions(schema, where: str) -> dict[str, str]:
    """Every description in a JSON schema, however deeply nested, by its place."""
    found: dict[str, str] = {}
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key == "description" and isinstance(value, str):
                found[f"{where}.description"] = value
            else:
                found.update(_descriptions(value, f"{where}.{key}"))
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            found.update(_descriptions(value, f"{where}[{index}]"))
    return found


def _prompts() -> list:
    return asyncio.run(_server().list_prompts())


def _prompt_texts(name: str) -> str:
    result = asyncio.run(_server().get_prompt(name, {}))
    return "\n".join(m.content.text for m in result.messages)


def _agent_facing_texts() -> dict[str, str]:
    texts = {"instructions": _server().instructions or ""}
    for tool in _tools():
        texts[f"{tool.name}: description"] = tool.description or ""
        texts.update(_descriptions(tool.input_schema, f"{tool.name}: input_schema"))
    for prompt in _prompts():
        texts[f"{prompt.name}: title"] = prompt.title or ""
        texts[f"{prompt.name}: description"] = prompt.description or ""
        texts[f"{prompt.name}: text"] = _prompt_texts(prompt.name)
    return texts


def _sentences(text: str) -> list[list[str]]:
    """The words of every sentence of a text, without what is quoted or in brackets (names, JSON, examples)."""
    text = re.sub(r"\b(?:e\.g|i\.e|etc)\.", " ", text)
    before = None
    while before != text:  # from the inside out
        before, text = text, re.sub(r'\{[^{}]*\}|\[[^\[\]]*\]|\([^()]*\)|"[^"]*"', " ", text)
    return [re.findall(r"[A-Za-z]+", sentence) for sentence in re.split(r"(?<=[.!?])\s+|\n+", text)]


def _vocabulary(texts) -> frozenset[str]:
    """The words (lower case) of every sentence of the texts that has a word of ENGLISH_ONLY."""
    return frozenset(w.lower() for text in texts for words in _sentences(text)
                     if ENGLISH_ONLY & {w.lower() for w in words} for w in words)


def _known(word: str, vocabulary: frozenset[str]) -> bool:
    """The word is in the vocabulary, as it is or without the ending of an English plural or verb (-s, -es)."""
    word = word.lower()
    return any(w in vocabulary for w in (word, word.removesuffix("s"), word.removesuffix("es")))


def _english(words: list[str], vocabulary: frozenset[str]) -> bool:
    return bool(ENGLISH_ONLY & {w.lower() for w in words}) or all(_known(w, vocabulary) for w in words)


def _german(text: str, vocabulary: frozenset[str] = frozenset()) -> list[str]:
    """What looks German in a text: findings of the hygiene check per line, German letters, a German function word,
    and sentences that are not English by their words (an English function word, or only words of `vocabulary`)."""
    found = []
    for line in text.splitlines():
        found += [f"{rule}: {match!r}" for rule, _column, match in check_clean.scan_line(line) if rule in GERMAN_RULES]
    found += [f"letter: {letter!r}" for letter in GERMAN_LETTERS.findall(text)]
    found += [f"function word: {word!r}" for word in re.findall(r"[A-Za-z]+", text)
              if word.lower() in GERMAN_FUNCTION_WORDS]
    found += [f"not English: {' '.join(words)!r}" for words in _sentences(text)
              if len(words) >= SENTENCE_MIN_WORDS and not _english(words, vocabulary)]
    return found


def test_every_tool_and_every_parameter_is_described():
    tools = {tool.name: tool for tool in _tools()}
    assert set(tools) == TOOLS
    prompts = {prompt.name: prompt for prompt in _prompts()}
    assert set(prompts) == PROMPTS
    for name, prompt in prompts.items():
        assert (prompt.description or "").strip(), name
        assert _prompt_texts(name).strip(), name
    assert (_server().instructions or "").strip()
    for name, tool in tools.items():
        assert (tool.description or "").strip(), name
        for parameter, schema in tool.input_schema["properties"].items():
            assert (schema.get("description") or "").strip(), f"{name}: {parameter}"


def test_the_numbers_in_the_descriptions_are_those_of_the_code():
    """Every limit a description states is the constant the code uses: a changed constant shows here, also where the
    text cannot be built from it (the renderer is loaded only in its worker processes, not with the server)."""
    from manypens.draw import images, mcp_jobs, render
    from manypens.draw.agent_edits import TEXT_FONT_SIZE
    from manypens.draw.limits import limits

    tools = {tool.name: tool for tool in _tools()}
    font, opacity = limits().font_size, limits().opacity
    font_range = f"fontSize {font.min:g}\N{EN DASH}{font.max:g}"
    create = tools["draw_create_elements"].input_schema["properties"]["elements"]["description"]
    assert f"{font_range} for text (default {TEXT_FONT_SIZE})" in create
    assert f"opacity {opacity.min:g}\N{EN DASH}{opacity.max:g} " in create
    update = tools["draw_update_elements"].input_schema["properties"]["elements"]["description"]
    assert f"{font_range} changes the text size" in update
    png = tools["draw_render_png"]
    assert f"a margin of {render.PADDING} board units" in png.description
    assert f"at most {mcp_jobs.RENDER_QUEUE_PER_KEY} per key at once" in png.description
    assert f"no free renderer within {mcp_jobs.RENDER_WAIT_S:g} s" in png.description
    scale = png.input_schema["properties"]["scale"]["description"]
    assert render.MAX_AREA % 1_000_000 == 0
    assert (f"limited to {render.MAX_EDGE} px per edge and {render.MAX_AREA // 1_000_000} million pixels in "
            "total") in scale
    upload = tools["draw_upload_image"].description
    assert images.MAX_BYTES % 1_000_000 == 0 and images.MAX_PIXELS % 1_000_000 == 0
    assert f"up to {images.MAX_BYTES // 1_000_000} MB" in upload
    assert f"at most {images.MAX_PIXELS // 1_000_000} million pixels" in upload


def test_a_tool_that_changes_names_the_role_an_access_key_has():
    """Access keys have the role editor or viewer (manypens.core.apikeys.KEY_ROLES): a tool that changes something
    needs an editor key and says so; no text names another role of a key."""
    assert set(KEY_ROLES) == {"editor", "viewer"}
    for tool in _tools():
        if not tool.annotations.read_only_hint:
            assert "Needs an access key with the editor role." in tool.description, tool.name
    for where, text in _agent_facing_texts().items():
        assert "owner role" not in text, where


def test_tool_descriptions_parameter_descriptions_and_instructions_contain_no_german():
    texts = _agent_facing_texts()
    assert len(texts) >= 1 + len(TOOLS) + 3 * len(PROMPTS)
    vocabulary = _vocabulary(texts.values())
    german = {where: found for where, text in texts.items() if (found := _german(text, vocabulary))}
    assert not german, german


def test_the_detection_recognizes_german():
    # Spelled backwards and by code point, so that this file itself stays free of German text.
    assert _german("tsi thcin sad"[::-1])
    assert _german("Gr" + chr(0xF6) + chr(0xDF) + "e")
    vocabulary = _vocabulary(_agent_facing_texts().values())
    assert not _german("Rectangle in board coordinates: x, y, width, height.", vocabulary)
    # One function word alone, which the hygiene check lets pass in a line of code
    listing = ".sdraoB eid tetsiL"[::-1]
    assert not [r for r, _c, _m in check_clean.scan_line(listing) if r in GERMAN_RULES]
    assert _german(listing)
    # German without umlauts and without a German word the hygiene check knows: no English function word
    nodes = "netsaK eualb ,netonK etor tlaM"[::-1]
    assert not [r for r, _c, _m in check_clean.scan_line(nodes) if r in GERMAN_RULES]
    assert _german(nodes)
    # English that is quoted or in brackets does not count, the sentence around it does
    assert not _german('Arrows (startBinding, endBinding) bind to shapes. Use "Order received" as a label.')


def test_words_that_are_english_and_german_do_not_make_a_sentence_english():
    vocabulary = _vocabulary(_agent_facing_texts().values())
    # German whose only function word is one of AMBIGUOUS
    for german in ("netsaK eualb ni netonK etor tlaM", "GNP ni draoB tredneR", "tor os netsaK tlaM"):
        sentence = german[::-1] + "."
        assert not [r for r, _c, _m in check_clean.scan_line(sentence) if r in GERMAN_RULES]
        assert _german(sentence, vocabulary), sentence
    # Terse English without a function word: its words are those of the other texts
    for english in ("Returns id, name, size.", "Draws rectangles, ellipses, diamonds.", "Bound arrows follow shapes.",
                    "Rectangle in board coordinates: x, y, width, height."):
        assert not _german(english, vocabulary), english
        assert _german(english), english  # without the vocabulary, only the function words count
    # A terse sentence with a word that no English sentence of the texts uses is not taken on trust
    assert _german("Returns id, name, flavour.", vocabulary)


def test_german_slipped_into_a_description_is_found(monkeypatch):
    """Counter-check against the server: a tool with a German description, a German parameter description, and a
    prompt with German text make the test of the texts fail."""
    original = mcp_server.add_tools

    def with_german(server, tools):
        original(server, tools)

        @server.tool(name="draw_list_more", description=".sdraoB eid tetsiL"[::-1])
        async def list_more(name: Annotated[str, Field(description="sdraoB sed emaN"[::-1])],
                            color: Annotated[str, Field(description="netsaK eualb ni netonK etor tlaM"[::-1])]) -> str:
            return name + color

        @server.prompt(name="draw_more", description="An English description of a prompt.")
        def more() -> str:
            return "netsaK eualb ,netonK etor tlaM"[::-1]

    monkeypatch.setattr(mcp_server, "add_tools", with_german)
    texts = _agent_facing_texts()
    vocabulary = _vocabulary(texts.values())
    german = {where: found for where, text in texts.items() if (found := _german(text, vocabulary))}
    assert set(german) == {"draw_list_more: description", "draw_list_more: input_schema.properties.name.description",
                           "draw_list_more: input_schema.properties.color.description", "draw_more: text"}
