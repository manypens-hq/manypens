#!/usr/bin/env python3
"""Repository hygiene check.

Fails when the repository contains German text, German file or directory
names, or provenance data embedded in images and other files. Everything here
is meant to be readable on its own and written in English; translation files
and similar exceptions are listed explicitly in the allow list next to this
script.

Usage:
    check_clean.py [PATH ...]    scan the given files or directories
                                 (default: the whole repository)
    check_clean.py --report      count findings per rule and per path, exit 0
    check_clean.py --git-log     check commit messages and branch and tag
                                 names instead of files

Exit codes: 0 = clean, 1 = findings, 2 = usage or configuration error.

Every run says on standard error which rule sets it used.

How the rules decide
--------------------

German text is found in three ways. Umlauts and the sharp s are reported by
the character rule. The word rule splits every line into words, splitting
identifiers at underscores, digits, and camelCase boundaries and ignoring
case, and then reports the line if

- one word is on the list of German words or has a typically German shape
  (endings, compound joints, consonant clusters, transliterated umlauts,
  frequent stems), or
- two different words are on the list of ambiguous words, which also occur in
  English text, names, or abbreviations, or
- one ambiguous word stands next to a word from the list of look-alikes, which
  are everyday English words that are German words as well.

A single ambiguous word in an otherwise English line is not reported, and
neither is German that consists only of words shared with English.

Paths are checked one component at a time and reported on line 0. A finding
in a directory name is reported once per run under the path of that directory
with a trailing slash ("docs/notes/"), not once for every file below it; a
finding in a file name is reported under the path of the file. The rule
"german-path" replaces the two German text rules for paths. It splits a
component into words like the word rule does and, in addition, recognizes
compounds written without a separator: a word that contains a listed compound,
or that can be split completely into known German words of which at least one
is not an English word as well.

The rule "embedded-metadata" looks for provenance data, in every file:

- byte marks of content credentials (C2PA manifests in JUMBF boxes) and of XMP
  packets, in binary files as plain bytes and in text files line by line;
- PNG text, EXIF, and content credential chunks; the PNG structure is parsed,
  also for PNG images inside ICO files;
- JPEG application segments 1 (EXIF, XMP) and 11 (JUMBF) and comments, and
  EXIF and XMP chunks of WebP files;
- JPEG application segment 13 (the resources of Photoshop with IPTC data);
- comments and XMP packets of GIF images;
- the TIFF tags that name the software, the artist, or the host computer, or
  that hold or point to XMP, IPTC, Photoshop, EXIF, or GPS data, in the first
  16 image file directories of the chain;
- the entries /Author, /Creator, and /Producer of the document information
  of a PDF file, with their value or a reference to it, where they are not
  compressed;
- in SVG and XML files the metadata element, RDF, editor namespaces, and a
  comment that starts with "Generator";
- Base64 blocks of 64 characters or more in text files, which may continue
  over lines that hold nothing but Base64. A block is decoded and checked like
  a binary file, including embedded PNG images.

Fonts are only checked for the byte marks, because their naming tables hold
the copyright and license notices that have to stay. Findings in a binary file
are reported on line 0, findings in a Base64 block on the line it starts on.
Compressed data (archives, compressed fonts, compressed PNG text) is not
unpacked.

Files with a known binary suffix or with NUL bytes are not scanned as text. A
text file that is not valid UTF-8 is reported under the rule "undecodable" and
then scanned as Latin-1.

With --git-log the same text rules run on every line of the commit messages
and on the names of branches and tags. Lines that name people or other
repositories are left out, in exactly the forms Git and the hosting services
write: after the subject, a trailer Co-authored-by, Signed-off-by,
Reviewed-by, Acked-by, Tested-by, or Reported-by that holds a name and an
address in angle brackets and nothing else, and as the subject a merge
("Merge pull request #7 from account/branch", "Merge branch 'name'", with
"of ..." and "into ..."; a branch name has no white space). With
--identity, every commit whose author or committer is someone else is
reported as well.

Known limits
------------

The rules find German by its words, not by its grammar, so a green run does
not prove that everything is English:

- German words that are on no list and have none of the shapes are not found,
  in lines and in path components alike (rare nouns, verbs, and short
  compounds). A line with one word that is also English ("Format der
  Position") is not reported either.
- Proper names can look German ("Schmidt" has a German shape) and are then
  reported; such a file gets an entry in the allow list.
- Words that are German and English as well ("hinter", "mitten", "gift") only
  count together with an ambiguous word.

Provenance data is found where it is stored as plain bytes or in the
structures listed above. Not found are compressed data (PDF object streams,
compressed fonts, archives), the metadata of formats not listed here (for
example HEIC, AVIF, MP4, or BigTIFF), and generator notes in SVG files outside a
comment of that form (for example in a desc element).

Additional rules
----------------

A project or a maintainer can add rules of their own without changing this
script. They live in a directory outside the repository that is named with
--rules or, without that option, in the environment variable
CHECK_CLEAN_RULES. Nothing is ever loaded from the repository that is checked:
a directory inside it that holds tracked files is refused. The directory holds

- rules.py with a function "extension(api)" that gets this module and returns
  an api.Extension, and
- optionally allow.toml, in the format of the allow list next to this script;
  its entries are added to the default allow list (not to one given with
  --allow-file).

An Extension has a name for the line about the rule sets and may have

- rules: each a Rule with the name the findings are reported under, a function
  that returns (zero-based column, matched text) for every finding in a line
  (Rule.from_pattern builds one from a regular expression), the scopes it
  applies to (file content, path components, lines of commit messages, ref
  names), and whether its findings are listed before or after those of the
  built-in rules for the same line;
- blob_patterns: (label, bytes pattern) pairs that are searched in binary
  content and in decoded Base64 blocks and reported under "embedded-metadata";
- identity: the default for --identity;
- german_words, german_path_compounds, german_word_pattern: more words that
  count as German on their own, more compounds for the path rule, and a
  pattern for more word shapes;
- strict_commit_messages: check the trailers and merge subjects as well;
- allow_file: an allow list of its own, whose entries are added to the
  default allow list like those of allow.toml. When the extension names
  none, it is the allow.toml of the directory, if there is one; when it
  names one, the allow.toml of the directory is not read.

The names of the additional rules can be used in allow lists while the
extension is loaded. tests/test_check_clean.py has an example.
"""

from __future__ import annotations

import argparse
import binascii
import dataclasses
import fnmatch
import os
import re
import struct
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from importlib import util as importlib_util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ALLOW_FILE = Path(__file__).resolve().with_name("check_clean_allow.toml")
RULES_ENV = "CHECK_CLEAN_RULES"
RULES_MODULE = "rules.py"
RULES_ALLOW_FILE = "allow.toml"
BUILT_IN = "built-in"

RULE_GERMAN_CHARS = "german-chars"
RULE_GERMAN_WORDS = "german-words"
RULE_UNDECODABLE = "undecodable"
RULE_GERMAN_PATH = "german-path"
RULE_EMBEDDED_METADATA = "embedded-metadata"
RULE_IDENTITY = "identity"

CONTENT_RULES = (
    RULE_GERMAN_CHARS,
    RULE_GERMAN_WORDS,
    RULE_UNDECODABLE,
    RULE_GERMAN_PATH,
    RULE_EMBEDDED_METADATA,
)

# Where a rule applies: the lines of a file, the components of a path, the
# lines of a commit message, and the names of branches and tags.
SCOPE_CONTENT = "content"
SCOPE_PATH = "path"
SCOPE_MESSAGE = "commit-message"
SCOPE_REF = "ref-name"
ALL_SCOPES = frozenset({SCOPE_CONTENT, SCOPE_PATH, SCOPE_MESSAGE, SCOPE_REF})


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_GERMAN_CHARS_PATTERN = re.compile("[äöüÄÖÜß]")

# Words are runs of letters, split once more at camelCase boundaries, so the
# parts of identifiers are compared with the word lists one by one.
_WORD_PATTERN = re.compile(r"[A-Za-zÀ-ɏ]+")
_CAMEL_PART_PATTERN = re.compile(r"[A-ZÀ-Þ]+(?![a-zß-ɏ])|[A-ZÀ-Þ]?[a-zß-ɏ]+")

# One of these is enough to flag a line: they are not English words. Words
# with umlauts are left out because the character rule finds them; their
# spellings with ae, oe, and ue are included.
_GERMAN_STRONG_WORDS = _words(
    """
    andernfalls auf bei gegebenenfalls grosse grossen grosser jedenfalls keinesfalls
    notfalls stabil vom wie
    bzgl evtl ggf inkl usw zzgl
    aber alle allem allen aller alles andere anderem anderen anderer anderes anstatt auch
    ausser bereits bevor beim beide beiden bisher bzw dabei dadurch dafuer dagegen daher
    dahinter damit danach daneben dann daran darauf daraus darf darin darueber darum
    darunter dass davon davor dazu dein deine denen denn dennoch deren derselbe derselben
    deshalb dessen desselben diese dieselbe dieselben diesem diesen dieser dieses doch
    dort drei durch duerfen ebenfalls ebenso eigene eigenen eigener eigenes eine einem einen
    einer eines einmal einige einigen erst erste ersten erster erstes etwa etwas euch
    fuenf fuer ganz ganze ganzen ganzes gegen genau genauso gerade gibt gilt habe haben
    hatte hatten hinaus hinzu ihm ihn ihnen ihr ihre ihrem ihren ihrer immer indem
    innerhalb inzwischen jede jedem jeden jeder jedes jedoch jetzt jeweils kann kannst kein
    keine keinem keinen keiner keines koennen koennte konnte mehr mehrere mehreren muss
    muessen musste nach nachdem nachher neben nein nicht nichts nie niemand nirgends noch
    nur oben oder ohne schon sechs sehr sein seine seinem seinen seiner seines seit seitdem
    selbe selben selbst sich sieben sind sobald sodass sofern sofort sogar solange solche
    soll sollen sollte sollten sondern sonst soweit sowie sowohl statt stets trotz trotzdem
    ueber ueberall und uns unser unsere unten unter viel viele vielen vier voll vorbei
    vorher waehrend wann warum wegen weder weil weiter weitere weiteren weiterhin welche
    welchem welchen welcher welches wenig weniger wenn werden wieder wir wird wobei
    wodurch wofuer wohl worden wurde wurden wuerde wuerden zehn zuerst zugleich zuletzt zum
    zur zurueck zusammen zuvor zwar zwei zweimal zweite zweiten zweiter zwischen

    bekommt bekommen bleibt bleiben braucht brauchen bringt bringen darf duerfen endet
    enden erscheint fehlt fehlen findet folgt folgen fragt gehen geht gehoert gelten
    gemacht gesetzt gibt haelt heisst kommt kommen laesst laeuft laufen legt
    legen lesen liegt liegen liest macht machen meldet nennt nimmt nehmen passt
    reicht sagt scheitert schickt sehen sendet senden setzt setzen sieht steht stehen
    stellt traegt trennt tritt wartet warten weiss wirkt zeigt zeigen ziehen zieht

    abstand adresse adressen aktion aktionen aktuelle aktuellen alte alten angaben anlegen
    ansehen anwendung anzahl anzeige arbeit aufbau aufruf ausnahme auswahl bearbeiten beendet
    beispiel benutzer besitzer betrieb bewegt bild bilder bildern bitte blau breite buchstabe
    buchstaben daten datei dateien datenbank dauer dauert direkt dokument doppelt druck dunkel
    dunklen ebene ebenen ecke ecken echte echten eingabe eingaben einheit einheiten eintrag
    einzeln elemente elementen ende entfernen entfernt ereignis ereignisse ergebnis erlaubt
    erneut erstellen erstellt erzeugen erzeugt falsch falsche farbe farben fehler feld felder
    feldern fenster fertig feste formen fremde fremden frei freie gast geheimnis gelesen
    geladen gefunden gesendet gesperrt gespeichert getrennt gleich gleiche gleichen grenze
    grenzen grosse grund gruppe gruppen gueltig hilfe hinweis hinweise hintergrund hoehe
    inhalt inhalte karte kennung kennungen klein kleine kleiner klick konto konten kopie
    kopieren kreis kurz kurze laenge lage leer leere leser letzte letzten linie linien linke
    liste loeschen meldung meldungen mitglied mitglieder mitte nachricht nachrichten namen
    neu neuen neuer neues nummer nutzer oeffnen ordner passwort pfad pfade pfeil pfeile platz
    punkt punkte punkten rahmen raum rechte rechts rechteck regel regeln reihe reihenfolge
    richtung rolle rollen runde schliessen schluessel schrift schritt schritte schutz seite
    seiten sekunde sekunden sichtbar sitzung sitzungen spalte spalten speicher speichern
    sperren sprache stelle stellen stil strich striche stufe stufen stunde stunden tabelle
    tabellen tasten teil teile teilnehmer tiefe titel ueberschrift ungueltig unbekannt
    unbekannte ursprung verbindung verbindungen vergeben verlauf versuch versuche verweis
    verwendet vorhanden vorlage wahl weg wert werte wirklich zahl zahlen zeichen zeichnen
    zeichnet zeiger zeile zeilen zeit ziel zufall zugriff zustand zweck
    abbrechen acht aktiv allein anfang beenden beginnt beides breit dich eins entweder
    erhalten erlauben familie geben genug grau gruen halbe hoch insgesamt kanal karten kaputt
    lassen laut lesbar lokal maus mein melden mindestens nahe nennen netz optionen
    papier passen personen profil quelle relativ schwarz siehe spaet summe tage telefon tief
    tippen tragen typen uhr unterschied variante verschiedene wege weit welt ziffer
    """
)

# These also occur in English text, names, or abbreviations ("die", "MIT",
# "von"). A line is flagged only when it contains two different ones.
_GERMAN_WEAK_WORDS = _words(
    """
    als aus bis das dem den der des die ein hier im ist mit neue sie vor wer von zu
    """
)
_GERMAN_WEAK_THRESHOLD = 2

# These are everyday English words or common short names in code. They only
# count together with at least one word from the previous list ("der Tag").
_GERMAN_LOOKALIKE_WORDS = _words(
    """
    ab alt art bad da er es falls fast gift gut hat hinter je lang mal mitten nun ob ort rest
    rot stand tag um
    """
)

# Word shapes that are typical for German and practically absent from English:
# noun and adjective endings, linking forms inside compounds, consonant
# clusters, transliterated umlauts, and frequent stems. Applied to words of
# five letters or more.
_GERMAN_SHAPE_PATTERN = re.compile(
    r"(?:ung|ungen|keit|keiten|heit|heiten|schaft|schaften|ieren|iert|ierte|ierten"
    r"|lich|liche|lichen|licher|liches|lichem|isch|ische|ischen|ischer|isches|ischem"
    r"|[bcdfghklmprstz]nis|[bcdfghklmprstz]nisse|[a-z]{3}weise"
    r"|[a-z]{3}ende|[a-z]{3}enden|[a-z]{3}endem|[a-z]{4}ig(?:en|em|es)"
    r"|[a-z]{2}zu[a-z]{3,}en|stell(?:e|en|t|te|ten)|weis(?:e|en|t)?)$"
    r"|ungs[a-z]|(?:keit|heit|schaft)s[a-z]|stellung|tzt|sch[lmnr]|schw(?!a)|[aeiou]cht"
    r"|eich|zahl|wahl|fehl|[aou]ehl|wohl|hohl|jahr|fahr|mehr|sehr|wahr|kehr|lehr"
    r"|[aou]ehr|iess|oess|aess(?!iv)|^zw(?:ei|isch|eck|ang|oelf)|^pf(?:ad|eil|lich|leg)"
    r"|empf(?!il|ail)|kopf"
    r"|(?:ae|oe|(?<![gq])ue)(?:nder|ffn|hnl|ngl|rz|ck|nft|ltig|sch|ss|nn|rf|tz|chst|ng"
    r"|mm|ll|ft|lt|gt|g[et]|g[et]n|hn)"
    r"|(?:ae|(?<![gq])ue)ch|(?<![gq])ue(?:ber|rd)|^(?:aeuss|oeff|uebl|uebr)"
    r"|zeich|zeig|zeug|netzwerk|speich|nutz|(?<!par)setz|sitz|satz|platz|sperr"
    r"|druck|glied|zugriff|einlad|anmeld|abmeld|arbeit|eingab|ausgab"
    r"|(?:an|auf|vor|rueck)gabe|abfrag|anfrag|entfern|anzahl|zeile|spalte|breite|farb"
    r"|^datei|datei(?:en)?$|bild|ebene|punkt|(?<!o)strich|pfeil|rahmen"
    r"|inhalt|enthalt|behalt|kennung|konto|verbind|(?<!q)wert|feld|grenz|klein|schrift"
    r"|sprach|deutsch|wort(?!h)|(?:ein|auf|an|be|ver|nach|vor|bei)trag|lauf|folge"
    r"|erfolg|reihe|gruppe|kopie|zeit(?!geist)|seite(?!ra|m)|^erstell|hinzu|stueck"
    r"|zustand|aufsteig|absteig|eltern|wechsel|fremd|dunkl|dunkel|rechn|zieh|wiesen"
    r"|brochen|bunden|teil|sicher|wieder|weiter|vorhand|bekannt|gemein|einmal"
    r"|beispiel|geheim|trenn|scheib|fenster|tastatur|^maus(?!ol)|klick"
    r"|klapp|knopf|dreh|schieb|schob|schalt|schick|schuss|schutz|schau|schaff|schaed"
    r"|schoss|nehm|erkenn|muster|beliebig|eindeutig|einzel|skript|objekt|prozess"
    r"|instanz|referenz|ktion|dezimal|lizenz|^zentr|zertifi|zykl"
    r"|^ko(?:nf|mb|mp|ord|mm|nst|ntr|nte|nto|rr|pi)|^kateg|^klamm"
    r"|^ge(?![tno])[a-z]{3,}(?:(?<![cn])t|en|te|ten|ter|tes|tem|ene|ener)$"
    r"|^ver(?!t|ify)[a-z]{3,}(?:en|(?<![cn])t|ten)$"
    r"|^(?:ab|an|auf|aus|ein|vor|um|zu|nach|weiter|hoch|durch|unter|hin|her|mit|los|weg)"
    r"ge[a-z]{3,}(?:t|en|te|ten|ter|tes|ene|enen|ener)$"
    r"|^(?:auf|aus|ein|vor|nach|hoch|weiter|herab|heraus|hinein)[a-z]{3,}(?:en|(?<![cn])t)$"
    r"|[a-z]{3}(?:enen|enem|ntem|igem|anz|enz|anzen|enzen)$"
    r"|(?:ekt|ekte|ekten|ektes|ekts|ntik|afik|ogik|hnik|stik|ysik|usik|(?<!fra)ktur|atur|ntur)$"
)
_GERMAN_SHAPE_MIN_LENGTH = 5

# Abbreviations written with full stops.
_GERMAN_ABBREVIATION_PATTERN = re.compile(r"\b(?:z\.\s?B|d\.\s?h|u\.\s?a|o\.\s?g|i\.\s?d\.\s?R)\.")

# English words and names that have one of the shapes above.
_GERMAN_SHAPE_EXCEPTIONS = _words(
    """
    aqualung bahrain cliche dahlia fahrenheit gerrit gesdot gestalt hamstrung ischr lichen
    liechtenstein overhung richtext sprung strung suchthat underslung unstrung unsung
    """
)

# German words that are also English words or common names in code. In a path
# they only count as parts of a compound that has at least one part from the
# list of German words or with a German shape.
_GERMAN_COMPOUND_PARTS = _words(
    """
    art band bank bau board brief buch film form format foto hand haus land last modul name
    ort plan rest start stil system tag test text typ wand zug
    """
)
_GERMAN_COMPOUND_MIN_LENGTH = 7
_GERMAN_COMPOUND_PART_MIN_LENGTH = 3

# Lines of a commit message that name people, accounts, and branches of other
# repositories: they are not checked for German.
_NAMING_LINE_PATTERN = re.compile(
    r"(?i:co-authored-by|signed-off-by|reviewed-by|acked-by|tested-by|reported-by): "
    r"[^<>]+ <[^<>\s]+@[^<>\s]+>"
)
_MERGE_SUBJECT_PATTERN = re.compile(
    r"Merge pull request #\d+ from [\w.-]+/\S+"
    r"|Merge (?:remote-tracking )?branch '[^'\s]+'(?: of \S+)?(?: into \S+)?"
)
_EXTENSION_NAME_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")

_REF_KINDS = {"heads": "branch", "remotes": "remote branch", "tags": "tag"}
_REF_NAMESPACES = tuple(f"refs/{kind}" for kind in _REF_KINDS)

_BINARY_SUFFIXES = _words(
    """
    .7z .avif .bin .bmp .bz2 .class .dll .dylib .eot .exe .gif .gz .ico .jar .jpeg .jpg
    .mov .mp3 .mp4 .o .ogg .otf .pdf .png .pyc .so .tar .tgz .tif .tiff .ttf .wav .webm
    .webp .whl .woff .woff2 .xz .zip
    """
)
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_FONT_SUFFIXES = frozenset({".eot", ".otf", ".ttf", ".woff", ".woff2"})
_MARKUP_SUFFIXES = frozenset({".svg", ".xml"})
_MARKUP_STARTS = ("<?xml", "<svg")
_MARKUP_STARTS_BYTES = tuple(start.encode() for start in _MARKUP_STARTS)

# Byte marks of content credentials and of XMP packets.
_PROVENANCE_MARKS = ("c2pa", "jumb", "jumd", "contentauth")
_XMP_MARKS = ("<x:xmpmeta", "<?xpacket", "ns.adobe.com/xap")
_SVG_MARKS = ("<metadata", "rdf:RDF", "sodipodi", "inkscape")
# The box name that is followed by binary data must not be part of a word.
_MARK_PATTERN_SOURCE = "|".join(
    rf"(?<![A-Za-z]){mark}(?![a-z])" if mark == _PROVENANCE_MARKS[1] else re.escape(mark)
    for mark in _PROVENANCE_MARKS + _XMP_MARKS
)
_MARK_TEXT_PATTERN = re.compile(_MARK_PATTERN_SOURCE)
_MARK_BYTES_PATTERN = re.compile(_MARK_PATTERN_SOURCE.encode())
# The comment an editor writes at the top of the file ("<!-- Generator: Adobe Illustrator ... -->")
_SVG_GENERATOR = r"<!--\s*[Gg]enerator\b"
_SVG_MARK_PATTERN = re.compile(
    "|".join([*(re.escape(mark) for mark in _SVG_MARKS), _SVG_GENERATOR])
)
_SVG_MARK_BYTES_PATTERN = re.compile(_SVG_MARK_PATTERN.pattern.encode())

# A Base64 block: a long run, optionally continued on lines that hold nothing
# but Base64.
_BASE64_MIN_LENGTH = 64
_BASE64_PATTERN = re.compile(
    rf"[A-Za-z0-9+/]{{{_BASE64_MIN_LENGTH},}}"
    r"(?:\r?\n[ \t]*[A-Za-z0-9+/]+(?=\r?\n|=|\Z))*"
)
_BASE64_NESTING_LIMIT = 2

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_METADATA_CHUNKS = frozenset({b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"caBX"})
_PNG_KEYWORD_CHUNKS = frozenset({b"tEXt", b"iTXt", b"zTXt"})
_PNG_KEYWORD_MAX_LENGTH = 79
_ICO_HEADER_SIZE = 6
_ICO_ENTRY_SIZE = 16
_JPEG_START = b"\xff\xd8"
_JPEG_STANDALONE_MARKERS = frozenset({0x01, 0xD8, *range(0xD0, 0xD8)})
_JPEG_END_MARKERS = frozenset({0xD9, 0xDA})
# Application segment 13 holds the resources of Photoshop with the IPTC data
_JPEG_SEGMENTS = {0xE1: "APP1", 0xEB: "APP11", 0xED: "APP13", 0xFE: "comment"}
_WEBP_METADATA_CHUNKS = frozenset({b"EXIF", b"XMP "})
_GIF_SIGNATURES = (b"GIF87a", b"GIF89a")
_GIF_XMP_APPLICATION = b"XMP DataXMP"
# The tags of a TIFF image that name the software, the person, or the machine that made it, or
# that hold or point to another block of metadata (XMP, IPTC, the resources of Photoshop, EXIF,
# GPS). The copyright notice stays, as in fonts.
_TIFF_SIGNATURES = (b"II*\0", b"MM\0*")
_TIFF_METADATA_TAGS = {
    305: "Software",
    315: "Artist",
    316: "HostComputer",
    700: "XMP",
    33723: "IPTC",
    34377: "Photoshop",
    34665: "Exif",
    34853: "GPS",
}
_TIFF_IFD_LIMIT = 16
# The entries of the document information dictionary of a PDF file that name the people and the
# software that made it, written uncompressed
_PDF_INFO_PATTERN = re.compile(rb"/(Author|Creator|Producer)\s*(?:[(<]|\d+\s+\d+\s+R\b)")

_SKIPPED_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__"})
_FIELD_SEP = "\x1f"
_RECORD_SEP = "\x1e"


class ConfigError(Exception):
    """Raised for an invalid allow list or invalid command line paths."""


@dataclass(frozen=True)
class Hit:
    """One finding: where it is, which rule found it, and the matched text."""

    path: str
    line: int
    column: int
    rule: str
    text: str

    def format(self) -> str:
        return f"{self.path}:{self.line}:{self.column}: {self.rule}: {self.text}"


@dataclass(frozen=True)
class AllowEntry:
    """An explicit exception: a path glob, optionally narrowed to some rules
    and to lines that match a regular expression."""

    path: str
    rules: frozenset[str]
    pattern: re.Pattern[str] | None
    reason: str

    def covers(self, path: str, rule: str, line: str) -> bool:
        if not fnmatch.fnmatchcase(path, self.path):
            return False
        if self.rules and rule not in self.rules:
            return False
        return self.pattern is None or self.pattern.search(line) is not None


def load_allow_list(allow_file: Path) -> list[AllowEntry]:
    """Read and validate the allow list."""
    try:
        with allow_file.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        raise ConfigError(f"cannot read allow list {allow_file}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid allow list {allow_file}: {exc}") from exc

    unknown_tables = set(data) - {"allow"}
    if unknown_tables:
        raise ConfigError(f"{allow_file}: unknown keys {sorted(unknown_tables)}")
    raw_entries = data.get("allow", [])
    if not isinstance(raw_entries, list):
        raise ConfigError(f"{allow_file}: 'allow' must be an array of tables")

    entries: list[AllowEntry] = []
    for index, raw in enumerate(raw_entries, start=1):
        where = f"{allow_file}: entry {index}"
        if not isinstance(raw, dict):
            raise ConfigError(f"{where}: must be a table")
        unknown = set(raw) - {"path", "rules", "pattern", "reason"}
        if unknown:
            raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")
        path = raw.get("path")
        reason = raw.get("reason")
        if not isinstance(path, str) or not path:
            raise ConfigError(f"{where}: 'path' is required")
        if not isinstance(reason, str) or not reason.strip():
            raise ConfigError(f"{where}: 'reason' is required")
        rules = raw.get("rules", [])
        if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
            raise ConfigError(f"{where}: 'rules' must be a list of rule names")
        unknown_rules = set(rules) - rule_names()
        if unknown_rules:
            raise ConfigError(f"{where}: unknown rules {sorted(unknown_rules)}")
        pattern_text = raw.get("pattern")
        pattern: re.Pattern[str] | None = None
        if pattern_text is not None:
            if not isinstance(pattern_text, str):
                raise ConfigError(f"{where}: 'pattern' must be a string")
            try:
                pattern = re.compile(pattern_text)
            except re.error as exc:
                raise ConfigError(f"{where}: invalid pattern: {exc}") from exc
        entries.append(AllowEntry(path, frozenset(rules), pattern, reason))
    return entries


@dataclass(frozen=True)
class Rule:
    """An additional rule: `find` returns (zero-based column, matched text)
    for every finding in a line. With `first` its findings are listed before
    those of the built-in rules for the same line, otherwise after them."""

    name: str
    find: Callable[[str], Iterable[tuple[int, str]]]
    scopes: frozenset[str] = ALL_SCOPES
    first: bool = False

    @classmethod
    def from_pattern(
        cls,
        name: str,
        pattern: re.Pattern[str],
        scopes: Iterable[str] = ALL_SCOPES,
        *,
        first: bool = False,
    ) -> Rule:
        """A rule that reports every match of a regular expression."""

        def find(line: str) -> Iterator[tuple[int, str]]:
            for match in pattern.finditer(line):
                yield match.start(), match.group()

        return cls(name, find, frozenset(scopes), first)


@dataclass(frozen=True)
class Extension:
    """A set of additional rules, see "Additional rules" at the top."""

    name: str
    rules: Sequence[Rule] = ()
    blob_patterns: Sequence[tuple[str, re.Pattern[bytes]]] = ()
    identity: str | None = None
    german_words: Iterable[str] = ()
    german_path_compounds: Iterable[str] = ()
    german_word_pattern: re.Pattern[str] | None = None
    strict_commit_messages: bool = False
    # An allow list of the extension; load_extension() sets it to the allow.toml of the directory
    # when the extension names none.
    allow_file: Path | None = None


_extension: Extension | None = None
_german_words: frozenset[str] = _GERMAN_STRONG_WORDS
_german_path_compounds: tuple[str, ...] = ()
_german_word_pattern: re.Pattern[str] | None = None


def use_extension(extension: Extension | None) -> None:
    """Make the rules of an extension part of every scan, or none with None."""
    global _extension, _german_words, _german_path_compounds, _german_word_pattern
    _extension = extension
    if extension is None:
        _german_words, _german_path_compounds, _german_word_pattern = _GERMAN_STRONG_WORDS, (), None
    else:
        _german_words = _GERMAN_STRONG_WORDS | {word.lower() for word in extension.german_words}
        _german_path_compounds = tuple(sorted(extension.german_path_compounds))
        _german_word_pattern = extension.german_word_pattern


def active_extension() -> Extension | None:
    return _extension


def ambiguous_german_words() -> frozenset[str]:
    """The German words that also occur in English text and count only in pairs."""
    return _GERMAN_WEAK_WORDS


def rule_names() -> frozenset[str]:
    """The rule names an allow list may use."""
    extra = _extension.rules if _extension is not None else ()
    return frozenset(CONTENT_RULES) | {rule.name for rule in extra}


def _validated(extension: object, where: Path) -> Extension:
    if not isinstance(extension, Extension):
        raise ConfigError(f"{where}: extension() must return an Extension")
    name = extension.name
    if (
        not isinstance(name, str)
        or _EXTENSION_NAME_PATTERN.fullmatch(name) is None
        or re.sub(r"[^a-z0-9]", "", name.lower()) == re.sub(r"[^a-z0-9]", "", BUILT_IN)
    ):
        raise ConfigError(
            f"{where}: the extension needs a name of its own, made of letters, digits, "
            f"'.', '_' and '-': {name!r}"
        )
    for rule in extension.rules:
        if rule.name in CONTENT_RULES or rule.name == RULE_IDENTITY:
            raise ConfigError(f"{where}: rule name {rule.name!r} is taken by a built-in rule")
        unknown = set(rule.scopes) - ALL_SCOPES
        if unknown or not rule.scopes:
            raise ConfigError(f"{where}: rule {rule.name!r}: invalid scopes {sorted(unknown)}")
    return extension


def load_extension(directory: Path) -> Extension:
    """Load the additional rules of a directory (rules.py, optionally allow.toml)."""
    module_file = directory / RULES_MODULE
    if not module_file.is_file():
        raise ConfigError(f"no additional rules found: {module_file} does not exist")
    spec = importlib_util.spec_from_file_location("check_clean_rules", module_file)
    if spec is None or spec.loader is None:
        raise ConfigError(f"cannot load {module_file}")
    module = importlib_util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        extension = module.extension(sys.modules[__name__])
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"cannot load {module_file}: {type(exc).__name__}: {exc}") from exc
    extension = _validated(extension, module_file)
    allow_file = directory / RULES_ALLOW_FILE
    if extension.allow_file is None and allow_file.is_file():
        extension = dataclasses.replace(extension, allow_file=allow_file)
    return extension


def _tracked_inside(directory: Path, root: Path) -> bool:
    """Tell whether a directory lies inside a Git work tree at root and holds tracked files."""
    try:
        relative = directory.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    try:
        listing = _git(root, "ls-files", "-z", "--", relative.as_posix())
    except OSError:
        return False
    return listing.returncode == 0 and bool(listing.stdout.strip("\0"))


def configured_extension(
    directory: Path | None = None, root: Path | None = None
) -> Extension | None:
    """Load the extension named on the command line or else in the environment.

    Additional rules are code and are never taken from the repository that is
    checked: a directory inside it (or inside the repository of this script)
    that holds tracked files is refused.
    """
    if directory is None and os.environ.get(RULES_ENV):
        directory = Path(os.environ[RULES_ENV])
    if directory is None:
        return None
    for repository in {REPO_ROOT, root if root is not None else REPO_ROOT}:
        if _tracked_inside(directory, repository):
            raise ConfigError(
                f"additional rules must not be part of the repository: {directory} holds "
                f"tracked files of {repository}"
            )
    return load_extension(directory)


def default_allow_list() -> list[AllowEntry]:
    """The allow list next to this script and the one of the loaded extension."""
    entries = load_allow_list(DEFAULT_ALLOW_FILE) if DEFAULT_ALLOW_FILE.is_file() else []
    if _extension is not None and _extension.allow_file is not None:
        entries += load_allow_list(_extension.allow_file)
    return entries


def _extra_hits(line: str, scope: str, *, first: bool) -> Iterator[tuple[str, int, str]]:
    if _extension is None:
        return
    for rule in _extension.rules:
        if rule.first is first and scope in rule.scopes:
            for column, matched in rule.find(line):
                yield rule.name, column, matched


def _is_german_word(word: str) -> bool:
    if word in _german_words:
        return True
    if len(word) < _GERMAN_SHAPE_MIN_LENGTH or word in _GERMAN_SHAPE_EXCEPTIONS:
        return False
    if _GERMAN_SHAPE_PATTERN.search(word) is not None:
        return True
    return _german_word_pattern is not None and _german_word_pattern.search(word) is not None


def _german_word_hit(line: str) -> tuple[int, str] | None:
    abbreviation = _GERMAN_ABBREVIATION_PATTERN.search(line)
    if abbreviation is not None:
        return abbreviation.start(), abbreviation.group()
    weak: dict[str, int] = {}
    lookalike: dict[str, int] = {}
    for run in _WORD_PATTERN.finditer(line):
        for part in _CAMEL_PART_PATTERN.finditer(run.group()):
            word = part.group().lower()
            start = run.start() + part.start()
            if _is_german_word(word):
                return start, part.group()
            if word in _GERMAN_WEAK_WORDS:
                weak.setdefault(word, start)
            elif word in _GERMAN_LOOKALIKE_WORDS:
                lookalike.setdefault(word, start)
    if len(weak) >= _GERMAN_WEAK_THRESHOLD or (weak and lookalike):
        found = {**weak, **lookalike}
        return min(found.values()), " ".join(sorted(found, key=found.__getitem__))
    return None


def scan_line(
    line: str, scope: str = SCOPE_CONTENT, *, german: bool = True
) -> Iterator[tuple[str, int, str]]:
    """Yield (rule, zero-based column, matched text) for every finding in a line.

    The two German rules report at most one finding per line; without `german`
    they are left out. The additional rules that come first are included, the
    others are added by the callers.
    """
    yield from _extra_hits(line, scope, first=True)
    if not german:
        return
    chars = _GERMAN_CHARS_PATTERN.search(line)
    if chars is not None:
        yield RULE_GERMAN_CHARS, chars.start(), chars.group()
    words = _german_word_hit(line)
    if words is not None:
        yield RULE_GERMAN_WORDS, words[0], words[1]


def _is_german_compound(word: str) -> bool:
    """Tell whether a lower-case word is a German compound without separators.

    It is one if it contains a compound listed by an extension, or if it can be split
    completely into two or more parts that are German words or listed
    compound parts, at least one of them a German word of four letters or
    more. A linking "s" may follow a part.
    """
    if any(compound in word for compound in _german_path_compounds):
        return True
    if len(word) < _GERMAN_COMPOUND_MIN_LENGTH:
        return False

    def splits(start: int, parts: int, german: bool) -> bool:
        if start == len(word):
            return german and parts > 1
        for end in range(start + _GERMAN_COMPOUND_PART_MIN_LENGTH, len(word) + 1):
            part = word[start:end]
            known = _is_german_word(part)
            if not known and part not in _GERMAN_COMPOUND_PARTS:
                continue
            evidence = german or (known and len(part) > _GERMAN_COMPOUND_PART_MIN_LENGTH)
            follow = [end]
            if word[end : end + 1] == "s" and end + 1 < len(word):
                follow.append(end + 1)
            if any(splits(position, parts + 1, evidence) for position in follow):
                return True
        return False

    return splits(0, 0, False)


def german_path_hit(component: str) -> tuple[int, str] | None:
    """Return the position and text of the German part of one path component."""
    chars = _GERMAN_CHARS_PATTERN.search(component)
    if chars is not None:
        return chars.start(), chars.group()
    words = _german_word_hit(component)
    if words is not None:
        return words
    for run in _WORD_PATTERN.finditer(component):
        for part in _CAMEL_PART_PATTERN.finditer(run.group()):
            if _is_german_compound(part.group().lower()):
                return run.start() + part.start(), part.group()
    return None


def _scan_component(component: str) -> Iterator[tuple[str, int, str]]:
    yield from _extra_hits(component, SCOPE_PATH, first=True)
    german = german_path_hit(component)
    if german is not None:
        yield RULE_GERMAN_PATH, german[0], german[1]
    yield from _extra_hits(component, SCOPE_PATH, first=False)


def scan_path(
    path: str, allow: Sequence[AllowEntry] = (), seen_dirs: set[str] | None = None
) -> list[Hit]:
    """Check a path one component at a time; all findings are on line 0.

    A directory is reported under its own path with a trailing slash and only
    once per set of seen directories; the file name is reported under the path
    of the file. The column is the position in the whole path.
    """
    if seen_dirs is None:
        seen_dirs = set()
    hits: list[Hit] = []
    components = path.split("/")
    offset = 0
    for index, component in enumerate(components):
        is_file = index == len(components) - 1
        label = path if is_file else "/".join(components[: index + 1]) + "/"
        if is_file or label not in seen_dirs:
            seen_dirs.add(label)
            for rule, column, matched in _scan_component(component):
                if not any(entry.covers(label, rule, label) for entry in allow):
                    hits.append(Hit(label, 0, offset + column + 1, rule, matched))
        offset += len(component) + 1
    return hits


def _is_markup(path: str, text: str) -> bool:
    if os.path.splitext(path)[1].lower() in _MARKUP_SUFFIXES:
        return True
    return text.lstrip("\ufeff \t\r\n").startswith(_MARKUP_STARTS)


def _png_findings(data: bytes) -> Iterator[str]:
    """Yield the metadata chunks of a PNG image."""
    position = len(_PNG_SIGNATURE)
    while position + 8 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, position)
        if kind in _PNG_METADATA_CHUNKS:
            name = kind.decode("ascii")
            if kind in _PNG_KEYWORD_CHUNKS:
                payload = data[position + 8 : position + 8 + min(length, _PNG_KEYWORD_MAX_LENGTH)]
                keyword = payload.split(b"\0", 1)[0].decode("latin-1")
                yield f"PNG chunk {name} ({keyword!r})"
            else:
                yield f"PNG chunk {name}"
        if kind == b"IEND":
            break
        position += 12 + length


def _ico_findings(data: bytes) -> Iterator[str]:
    """Yield the metadata chunks of the PNG images inside an ICO file."""
    count = struct.unpack_from("<H", data, 4)[0]
    for index in range(count):
        entry = _ICO_HEADER_SIZE + _ICO_ENTRY_SIZE * index
        if entry + _ICO_ENTRY_SIZE > len(data):
            break
        size, offset = struct.unpack_from("<II", data, entry + 8)
        image = data[offset : offset + size]
        if image.startswith(_PNG_SIGNATURE):
            for finding in _png_findings(image):
                yield f"icon image {index + 1}: {finding}"


def _jpeg_findings(data: bytes) -> Iterator[str]:
    """Yield the metadata segments in the header of a JPEG image."""
    position = len(_JPEG_START)
    while position + 4 <= len(data) and data[position] == 0xFF:
        marker = data[position + 1]
        if marker == 0xFF:
            position += 1
            continue
        if marker in _JPEG_STANDALONE_MARKERS:
            position += 2
            continue
        if marker in _JPEG_END_MARKERS:
            break
        length = struct.unpack_from(">H", data, position + 2)[0]
        name = _JPEG_SEGMENTS.get(marker)
        if name is not None:
            payload = data[position + 4 : position + 2 + length]
            detail = " (Exif)" if marker == 0xE1 and payload.startswith(b"Exif\0") else ""
            yield f"JPEG {name} segment{detail}"
        position += 2 + length


def _webp_findings(data: bytes) -> Iterator[str]:
    """Yield the metadata chunks of a WebP image."""
    position = 12
    while position + 8 <= len(data):
        kind, length = struct.unpack_from("<4sI", data, position)
        if kind in _WEBP_METADATA_CHUNKS:
            yield f"WebP chunk {kind.decode('ascii').strip()}"
        position += 8 + length + (length & 1)


def _gif_findings(data: bytes) -> Iterator[str]:
    """Yield the comments and the XMP packets of a GIF image."""
    position = 13
    if len(data) < position:
        return
    flags = data[10]
    if flags & 0x80:  # a global color table follows the screen descriptor
        position += 3 * 2 ** ((flags & 0x07) + 1)
    while position < len(data):
        kind = data[position]
        if kind == 0x3B:  # the end of the file
            break
        if kind == 0x2C:  # an image: its descriptor, color table, code size, then data blocks
            if position + 10 > len(data):
                break
            local = data[position + 9]
            position += 10
            if local & 0x80:
                position += 3 * 2 ** ((local & 0x07) + 1)
            position += 1
        elif kind == 0x21 and position + 1 < len(data):
            label = data[position + 1]
            position += 2
            if label == 0xFE:
                yield "GIF comment extension"
            elif label == 0xFF and data[position + 1 : position + 12] == _GIF_XMP_APPLICATION:
                yield "GIF application extension (XMP)"
        else:
            break
        while position < len(data) and data[position]:  # the data blocks up to the empty one
            position += data[position] + 1
        position += 1


def _tiff_findings(data: bytes) -> Iterator[str]:
    """Yield the metadata tags of the image file directories of a TIFF image."""
    order = "<" if data.startswith(b"II") else ">"
    seen: set[int] = set()
    offset = struct.unpack_from(f"{order}I", data, 4)[0]
    while 8 <= offset < len(data) - 2 and offset not in seen and len(seen) < _TIFF_IFD_LIMIT:
        seen.add(offset)
        count = struct.unpack_from(f"{order}H", data, offset)[0]
        for index in range(count):
            entry = offset + 2 + 12 * index
            if entry + 12 > len(data):
                return
            tag = struct.unpack_from(f"{order}H", data, entry)[0]
            if tag in _TIFF_METADATA_TAGS:
                yield f"TIFF tag {_TIFF_METADATA_TAGS[tag]}"
        end = offset + 2 + 12 * count
        if end + 4 > len(data):
            return
        offset = struct.unpack_from(f"{order}I", data, end)[0]


def _structure_findings(data: bytes) -> Iterator[str]:
    """Parse the image and document formats that are recognized by their first bytes."""
    if data.startswith(_PNG_SIGNATURE):
        yield from _png_findings(data)
    elif data.startswith(_JPEG_START):
        yield from _jpeg_findings(data)
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        yield from _webp_findings(data)
    elif data.startswith(_GIF_SIGNATURES):
        yield from _gif_findings(data)
    elif data.startswith(_TIFF_SIGNATURES) and len(data) >= 8:
        yield from _tiff_findings(data)
    elif data.startswith(b"%PDF-"):
        for name in dict.fromkeys(m.group(1).decode() for m in _PDF_INFO_PATTERN.finditer(data)):
            yield f"PDF information entry /{name}"
    elif data.startswith((b"\0\0\1\0", b"\0\0\2\0")) and len(data) >= _ICO_HEADER_SIZE:
        yield from _ico_findings(data)


def _distinct(pattern: re.Pattern[bytes], data: bytes) -> list[str]:
    """Return every distinct match of a pattern, lower-cased, in order of appearance."""
    found: dict[str, None] = {}
    for match in pattern.finditer(data):
        found.setdefault(match.group().decode("ascii").lower())
    return list(found)


def scan_blob(data: bytes, *, marks_only: bool = False, depth: int = 0) -> list[str]:
    """Describe the provenance data in binary content.

    Each kind of byte mark is described once. With marks_only (fonts) the
    structure is not parsed and the patterns of an extension are not searched.
    """
    findings = [f"byte mark {mark!r}" for mark in _distinct(_MARK_BYTES_PATTERN, data)]
    if marks_only:
        return findings
    findings += _structure_findings(data)
    if _extension is not None:
        for label, pattern in _extension.blob_patterns:
            findings += [f"{label} {found!r}" for found in _distinct(pattern, data)]
    if data.lstrip().startswith(_MARKUP_STARTS_BYTES):
        findings += [f"markup {mark!r}" for mark in _distinct(_SVG_MARK_BYTES_PATTERN, data)]
        if depth < _BASE64_NESTING_LIMIT:
            for _start, nested in _base64_findings(data.decode("latin-1"), depth + 1):
                findings.append(f"Base64 block: {nested}")
    return findings


def _base64_findings(text: str, depth: int = 1) -> Iterator[tuple[int, str]]:
    """Decode the Base64 blocks in a text and yield (offset, description)."""
    for match in _BASE64_PATTERN.finditer(text):
        block = "".join(match.group().split())
        if len(block) % 4 == 1:
            block = block[:-1]
        try:
            data = binascii.a2b_base64(block + "=" * (-len(block) % 4))
        except binascii.Error:
            continue
        for finding in scan_blob(data, depth=depth):
            yield match.start(), finding


def _scan_content_line(line: str, markup: bool) -> Iterator[tuple[str, int, str]]:
    yield from scan_line(line)
    yield from _extra_hits(line, SCOPE_CONTENT, first=False)
    for match in _MARK_TEXT_PATTERN.finditer(line):
        yield RULE_EMBEDDED_METADATA, match.start(), match.group()
    if markup:
        for match in _SVG_MARK_PATTERN.finditer(line):
            yield RULE_EMBEDDED_METADATA, match.start(), match.group()


def scan_text(
    path: str,
    text: str,
    allow: Sequence[AllowEntry] = (),
    seen_dirs: set[str] | None = None,
) -> list[Hit]:
    """Scan the path and the content of one file. Line 0 stands for the path."""
    hits = scan_path(path, allow, seen_dirs)
    lines = text.splitlines()
    markup = _is_markup(path, text)
    for number, line in enumerate(lines, start=1):
        for rule, column, matched in _scan_content_line(line, markup):
            if any(entry.covers(path, rule, line) for entry in allow):
                continue
            hits.append(Hit(path, number, column + 1, rule, matched))
    if len(text) >= _BASE64_MIN_LENGTH:
        for start, finding in _base64_findings(text):
            line_start = text.rfind("\n", 0, start) + 1
            line_end = text.find("\n", start)
            line = text[line_start : line_end if line_end >= 0 else len(text)].rstrip("\r")
            if any(entry.covers(path, RULE_EMBEDDED_METADATA, line) for entry in allow):
                continue
            number = text.count("\n", 0, start) + 1
            column = start - line_start + 1
            text_of_hit = f"Base64 block: {finding}"
            hits.append(Hit(path, number, column, RULE_EMBEDDED_METADATA, text_of_hit))
        hits.sort(key=lambda hit: hit.line)
    return hits


def scan_binary(path: str, data: bytes, allow: Sequence[AllowEntry] = ()) -> list[Hit]:
    """Scan the content of a binary file; all findings are on line 0."""
    if any(entry.covers(path, RULE_EMBEDDED_METADATA, path) for entry in allow):
        return []
    marks_only = os.path.splitext(path)[1].lower() in _FONT_SUFFIXES
    return [
        Hit(path, 0, 1, RULE_EMBEDDED_METADATA, finding)
        for finding in scan_blob(data, marks_only=marks_only)
    ]


def _read_file(file: Path) -> tuple[bytes | None, str | None, bool]:
    """Return the bytes of a file, its text, and whether it could be decoded properly.

    Binary files (known suffixes, or NUL bytes without a UTF-16 byte order
    mark) have no text, unreadable files have neither bytes nor text. A text
    file that is not valid UTF-8 is decoded as Latin-1, so that it is still
    scanned, and marked as not decodable.
    """
    try:
        data = file.read_bytes()
    except OSError:
        return None, None, True
    text, decoded = _decode(file, data)
    return data, text, decoded


def _decode(file: Path, data: bytes) -> tuple[str | None, bool]:
    if file.suffix.lower() in _BINARY_SUFFIXES:
        return None, True
    if data.startswith(_UTF16_BOMS):
        try:
            return data.decode("utf-16"), True
        except UnicodeDecodeError:
            return None, True
    if b"\x00" in data:
        return None, True
    try:
        return data.decode("utf-8-sig"), True
    except UnicodeDecodeError:
        return data.decode("latin-1"), False


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _walk_files(root: Path) -> list[str]:
    found: list[str] = []
    for directory, subdirs, names in os.walk(root):
        subdirs[:] = sorted(name for name in subdirs if name not in _SKIPPED_DIRS)
        for name in names:
            found.append((Path(directory) / name).relative_to(root).as_posix())
    return found


def list_files(root: Path, targets: Sequence[str] = ()) -> list[str]:
    """List the files to scan as POSIX paths relative to the root.

    Inside a Git work tree these are the tracked files plus the untracked files
    that are not ignored. Elsewhere every file below the root is listed.
    """
    try:
        listing = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    except OSError:
        listing = None
    if listing is not None and listing.returncode == 0:
        candidates = [name for name in listing.stdout.split("\0") if name]
    else:
        candidates = _walk_files(root)

    selected = sorted(set(candidates))
    if targets:
        prefixes = [_relative_target(root, target) for target in targets]
        selected = [
            name
            for name in selected
            if any(
                prefix == "." or name == prefix or name.startswith(prefix + "/")
                for prefix in prefixes
            )
        ]
    return [name for name in selected if (root / name).is_file() and not (root / name).is_symlink()]


def _relative_target(root: Path, target: str) -> str:
    """Resolve a command line path, relative to the working directory or the root."""
    candidates = (
        [Path(target)] if Path(target).is_absolute() else [Path.cwd() / target, root / target]
    )
    for candidate in candidates:
        if candidate.exists():
            try:
                return candidate.resolve().relative_to(root.resolve()).as_posix()
            except ValueError:
                continue
    raise ConfigError(f"path not found inside the repository: {target}")


def scan_files(root: Path, targets: Sequence[str], allow: Sequence[AllowEntry]) -> list[Hit]:
    hits: list[Hit] = []
    seen_dirs: set[str] = set()
    for name in list_files(root, targets):
        data, text, decoded = _read_file(root / name)
        if not decoded and not any(entry.covers(name, RULE_UNDECODABLE, name) for entry in allow):
            hits.append(Hit(name, 0, 1, RULE_UNDECODABLE, "not valid UTF-8, scanned as Latin-1"))
        # The path of a binary file is still checked.
        hits.extend(scan_text(name, text if text is not None else "", allow, seen_dirs))
        if text is None and data is not None:
            hits.extend(scan_binary(name, data, allow))
    return hits


def _names_people(line: str, number: int) -> bool:
    """Tell whether a line of a commit message is a trailer or the subject of a merge."""
    if number == 1:
        return _MERGE_SUBJECT_PATTERN.fullmatch(line) is not None
    return _NAMING_LINE_PATTERN.fullmatch(line) is not None


def _scan_log_line(line: str, scope: str, *, german: bool = True) -> Iterator[tuple[str, int, str]]:
    yield from scan_line(line, scope, german=german)
    yield from _extra_hits(line, scope, first=False)


def _scan_ref_names(root: Path) -> list[Hit]:
    """Check the names of branches, remote-tracking branches, and tags."""
    refs = _git(root, "for-each-ref", "--format=%(refname)", *_REF_NAMESPACES)
    if refs.returncode != 0:
        raise ConfigError(f"git for-each-ref failed: {refs.stderr.strip()}")
    hits: list[Hit] = []
    for refname in refs.stdout.splitlines():
        kind, _, name = refname.removeprefix("refs/").partition("/")
        if kind == "remotes" and name.endswith("/HEAD"):
            continue
        label = f"{_REF_KINDS[kind]} {name}"
        for rule, column, matched in _scan_log_line(name, SCOPE_REF):
            hits.append(Hit(label, 0, column + 1, rule, matched))
    return hits


def scan_git_log(root: Path, revision: str = "HEAD", identity: str | None = None) -> list[Hit]:
    """Check the commit messages of the commits reachable from a revision.

    The names of all local branches, remote-tracking branches, and tags are
    checked as well. A repository without commits has no messages to check. In
    a shallow clone only the commits that are present are checked. With an
    identity ("Name <address>", given here or by the loaded extension), every
    commit with another author or committer is reported.
    """
    if identity is None and _extension is not None:
        identity = _extension.identity
    strict = _extension is not None and _extension.strict_commit_messages
    try:
        inside = _git(root, "rev-parse", "--is-inside-work-tree")
    except OSError as exc:
        raise ConfigError(f"cannot run git: {exc}") from exc
    if inside.returncode != 0:
        raise ConfigError(f"not a Git repository: {root}")
    hits = _scan_ref_names(root)
    if ".." not in revision and _git(root, "rev-parse", "--verify", "--quiet", revision).returncode:
        if revision == "HEAD":
            return hits
        raise ConfigError(f"unknown revision: {revision}")

    fields = _FIELD_SEP.join(["%H", "%an <%ae>", "%cn <%ce>", "%B"])
    log = _git(root, "log", f"--format={fields}{_RECORD_SEP}", revision, "--")
    if log.returncode != 0:
        raise ConfigError(f"git log failed: {log.stderr.strip()}")

    for record in log.stdout.split(_RECORD_SEP):
        record = record.strip("\n")
        if not record:
            continue
        commit, author, committer, message = record.split(_FIELD_SEP, 3)
        label = f"commit {commit[:12]}"
        for role, person in (("author", author), ("committer", committer)):
            if identity is not None and person != identity:
                hits.append(Hit(label, 0, 1, RULE_IDENTITY, f"{role} {person}"))
        for number, line in enumerate(message.splitlines(), start=1):
            german = strict or not _names_people(line, number)
            for rule, column, matched in _scan_log_line(line, SCOPE_MESSAGE, german=german):
                hits.append(Hit(label, number, column + 1, rule, matched))
    return hits


def format_report(hits: Sequence[Hit]) -> str:
    """Summarize findings per rule and per path."""
    by_rule = Counter(hit.rule for hit in hits)
    by_path = Counter(hit.path for hit in hits)
    lines = [f"Findings: {len(hits)}", "", "By rule:"]
    lines += [f"  {count:6d}  {rule}" for rule, count in sorted(by_rule.items())]
    lines += ["", "By path:"]
    lines += [f"  {count:6d}  {path}" for path, count in sorted(by_path.items())]
    return "\n".join(lines)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Find German text and path names and embedded provenance data.",
    )
    parser.add_argument("paths", nargs="*", help="files or directories (default: whole repository)")
    parser.add_argument(
        "--report",
        action="store_true",
        help="print counts per rule and per path and always exit 0",
    )
    parser.add_argument(
        "--git-log",
        action="store_true",
        help="check commit messages and ref names instead of files",
    )
    parser.add_argument(
        "--revision",
        default="HEAD",
        help="revision or range for --git-log (default: HEAD)",
    )
    parser.add_argument(
        "--identity",
        default=None,
        help="with --git-log: the only author and committer accepted, as 'Name <address>'",
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    parser.add_argument(
        "--allow-file",
        type=Path,
        default=None,
        help=f"allow list (default: {DEFAULT_ALLOW_FILE.name} next to this script)",
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help=(f"directory with additional rules, outside the repository (default: ${RULES_ENV})"),
    )
    args = parser.parse_args(argv)
    if args.git_log and args.paths:
        parser.error("--git-log does not take paths")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    root: Path = args.root.resolve()
    try:
        extension = configured_extension(args.rules, root)
        use_extension(extension)
        rule_sets = [BUILT_IN] + ([extension.name] if extension is not None else [])
        print(f"check_clean: rule sets: {', '.join(rule_sets)}", file=sys.stderr)
        if args.git_log:
            hits = scan_git_log(root, args.revision, args.identity)
            subject = "commit history"
        else:
            allow_file: Path | None = args.allow_file
            allow = default_allow_list() if allow_file is None else load_allow_list(allow_file)
            hits = scan_files(root, args.paths, allow)
            subject = "files"
    except ConfigError as exc:
        print(f"check_clean: error: {exc}", file=sys.stderr)
        return 2

    if args.report:
        print(format_report(hits))
        return 0
    for hit in hits:
        print(hit.format())
    if hits:
        print(f"check_clean: {len(hits)} finding(s) in {subject}", file=sys.stderr)
        return 1
    print(f"check_clean: {subject} clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
