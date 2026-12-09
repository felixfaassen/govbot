"""Unit tests for searching speaker turns in Tweede Kamer reports (VLOS) and Handelingen."""

import xml.etree.ElementTree as ET

from countries.nl.parliament import Adapter, same_debate, terms_of
from countries.nl.parliament_xml import (
    activity_turns,
    handelingen_turns,
    matching,
    passage,
    terms,
)

VLOS = "http://www.tweedekamer.nl/ggm/vergaderverslag/v1.0"


def _speaker(first, surname, party):
    return (
        f"<spreker><fractie>{party}</fractie><verslagnaam>{surname}</verslagnaam>"
        f"<voornaam>{first}</voornaam><functie>lid Tweede Kamer</functie></spreker>"
    )


def test_activity_turns_carry_the_activity_and_the_motions():
    root = ET.fromstring(
        f'<vlosCoreDocument xmlns="{VLOS}"><vergadering><titel>11e vergadering</titel>'
        "<activiteit><onderwerp>Opvang Oekraïne</onderwerp><parlisid>2026A05661</parlisid>"
        f"<woordvoerder>{_speaker('Marina', 'Vondeling', 'PVV')}<isvoorzitter>false</isvoorzitter>"
        "<tekst><alinea><alineaitem>Mevrouw Vondeling (PVV):</alineaitem>"
        "<alineaitem>Drie moties.</alineaitem></alinea></tekst>"
        '<draadboekfragment soort="Motie indiening"><tekst><alineagroep><alinea>'
        "<alineaitem>overwegende dat Oekraïners heen en weer reizen;</alineaitem>"
        "</alinea></alineagroep></tekst></draadboekfragment></woordvoerder>"
        "</activiteit></vergadering></vlosCoreDocument>"
    )
    assert activity_turns(root) == [
        {
            "speaker": "Marina Vondeling",
            "party": "PVV",
            "role": None,
            "text": "Drie moties.\noverwegende dat Oekraïners heen en weer reizen;",
            "activity": "2026A05661",
            "title": "Opvang Oekraïne",
        }
    ]


def _beurt(first, surname, party, *lines):
    als = "".join(f"<al>{line}</al>" for line in lines)
    return (
        f"<spreekbeurt><spreker><naam><voornaam>{first}</voornaam>"
        f"<achternaam>{surname}</achternaam></naam><politiek>{party}</politiek></spreker>"
        f"<tekst><al-groep>{als}</al-groep></tekst></spreekbeurt>"
    )


def test_handelingen_turns_name_party_and_role():
    root = ET.fromstring(
        "<officiele-publicatie><handelingen><agendapunt>"
        + _beurt("Ingrid", "Michon-Derkzen", "VVD", "De voorzitter:", "Welkom.")
        + _beurt("Robert", "Asten van", "D66", "De heer Van Asten (D66):", "Stikstof.")
        + _beurt("Ingrid", "Michon-Derkzen", "VVD", "Dank u wel.")
        + _beurt("Bart", "Brink van den", "", "Minister Van den Brink:", "Ontraden.")
        + "<spreekbeurt><spreker><naam><voornaam>Marina</voornaam>"
        "<achternaam>Vondeling</achternaam></naam><politiek>PVV</politiek></spreker>"
        "<tekst><al-groep><al>Een motie.</al></al-groep><motie><al-groep>"
        "<al>constaterende dat;</al></al-groep><motie-info><al-groep>"
        "<al>Zij krijgt nr. 3.</al></al-groep></motie-info></motie></tekst></spreekbeurt>"
        "</agendapunt></handelingen></officiele-publicatie>"
    )
    turns = handelingen_turns(root)
    assert [(t["speaker"], t["party"], t["role"], t["text"]) for t in turns] == [
        ("Ingrid Michon-Derkzen", "VVD", "chair", "Welkom."),
        ("Robert Van Asten", "D66", None, "Stikstof."),
        ("Ingrid Michon-Derkzen", "VVD", "chair", "Dank u wel."),
        ("Bart Van den Brink", None, "Minister", "Ontraden."),
        ("Marina Vondeling", "PVV", None, "Een motie.\nconstaterende dat;"),
    ]


def test_terms_keep_quoted_phrases():
    assert terms('stikstof "Oekraïense ontheemden"  NATURA') == [
        "stikstof",
        "oekraïense ontheemden",
        "natura",
    ]


def test_passage_centres_on_the_term():
    text = "a" * 500 + " stikstof " + "b" * 500
    found = passage(text, "stikstof", 100)
    assert "stikstof" in found
    assert found.startswith("…") and found.endswith("…")
    assert len(found) == 102
    assert passage("kort", "stikstof") == "kort"


def test_matching_filters_on_terms_party_and_speaker():
    turns = [
        {
            "speaker": "Ingrid Michon-Derkzen",
            "party": "VVD",
            "role": "chair",
            "text": "Stikstof",
        },
        {
            "speaker": "Ulysse Ellian",
            "party": "VVD",
            "role": None,
            "text": "Over stikstof en natuur",
        },
        {
            "speaker": "Henk Vermeer",
            "party": "BBB",
            "role": None,
            "text": "Stikstof, boeren",
        },
    ]
    assert [t["speaker"] for t in matching(turns, "stikstof", party="vvd")] == [
        "Ulysse Ellian"
    ]
    assert [t["speaker"] for t in matching(turns, '"stikstof en"')] == ["Ulysse Ellian"]
    assert [t["speaker"] for t in matching(turns, None, speaker="michon")] == [
        "Ingrid Michon-Derkzen"
    ]
    assert matching(turns, "stikstof boeren")[0]["passage"] == "Stikstof, boeren"


def test_same_debate_by_subject_or_dossier():
    item = {"title": "Opvang Oekraïne", "dossiers": []}
    assert same_debate(item, "Tweeminutendebat Opvang Oekraïne (CD 2/7)")
    assert not same_debate(
        item, "Tweeminutendebat Veiligheid en Integriteit Defensie (CD 10/9)"
    )
    budget = {
        "title": "Begrotingen Defensie en Defensiematerieelbegrotingsfonds 2027",
        "dossiers": ["37020-X", "37020-K"],
    }
    assert same_debate(budget, "Begroting Defensie (37020-X) (1e TK)")
    assert not same_debate(budget, "Begroting Financiën (37020-IX)")


def test_terms_of_adds_party_and_speaker_and_drops_cql_syntax():
    assert terms_of(
        {"query": 'stikstof "a=b" (x)', "party": "PVV", "speaker": "Vondeling"}
    ) == [
        "stikstof",
        "a b",
        "x",
        "pvv",
        "vondeling",
    ]


def test_submitted_in_is_the_earliest_debate_of_the_case():
    def besluit(soort, day):
        return {"Agendapunt": {"Activiteit": {"Id": day, "Soort": soort, "Datum": day}}}

    zaken = [
        {
            "Besluit": [
                besluit("Stemmingen", "2026-12-01"),
                besluit("Wetgevingsoverleg", "2026-11-24"),
                besluit("Plenair debat (tweeminutendebat)", "2026-11-26"),
                {"Agendapunt": None},
            ]
        }
    ]
    assert Adapter._submitted_in(zaken)["Id"] == "2026-11-24"
    assert (
        Adapter._submitted_in([{"Besluit": [besluit("Stemmingen", "2026-12-01")]}])
        is None
    )
