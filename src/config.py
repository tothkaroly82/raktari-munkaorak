"""Közös beállítások: útvonalak, időszak, tevékenység-besorolás."""
from pathlib import Path

KOD = Path(__file__).resolve().parents[1]
PROJEKT = KOD.parent
FORRASOK = PROJEKT / "forrasok"
KIMENETEK = PROJEKT / "kimenetek"
DATA = KOD / "data"
OUTPUT = KOD / "output"

# Hivatalos munkaóra-fájl (2026-10-15-i változat, benne a Túlóra oszlop)
MUNKAORA_FAJL = next(p for p in FORRASOK.glob("Munka*.xlsx") if "szep.." in p.name)

# Vizsgált időszak és a normák bázisa
DATUM_TOL = "2019-01-01"
DATUM_IG = "2026-09-30"
# A statisztikai elemzés (regresszió, laza idő, vegyes modell) időszaka – a korábbi éveket üzletileg már vizsgáltuk
ELEMZES_TOL = "2025-01-01"
ELEMZES_IG = "2026-09-30"
BAZIS_TOL = "2026-01-01"
BAZIS_IG = "2026-09-30"

# Beosztások csoportjai (a hivatalos munkaóra-lap „Beosztás” oszlopa alapján)
RAKTAROS = ["raktáros"]
RAKTARI_VEZETES = ["raktárvezető", "váltásvezető"]

# PDA-tevékenységek besorolása (elfogadott döntések, Munkadokumentum)
# - kiszedés: zónák + más kiszedés (eshop, LK, SOL, CHIRIE…) + kézi kiszedés + segítés
# - beérkezés: ürítés + átvétel/betárolás
# - bérraktár (21): fele kiszedés, fele beérkezés
# - áttárolás/utántöltés/letárolás és az egyéb tevékenységek: nem produktív
# - ebédszünet (99): nem munkaidő
BERRAKTAR_KOD = "21"
SEGITES_KOD = "28"
EBED_KOD = "99"
CSOPORT_GRUPA = {
    "Kiszedes": "kiszedes",
    "Mas kisz.": "kiszedes",
    "Aruatvetel": "beerkezes",
    "Ürités": "beerkezes",
    "Rakodas": "rakodas",
    "Attarolas": "attarolas",
    "Egyeb": "egyeb_np",
}

# Rakodott furgon: az OD-ből induló belső és kiszervezett járatok furgonszáma (a futárcsomag nem furgon)
FURGON_TIPUSOK = ["Intern", "Externalizat"]
