"""Feltáró áttekintés a napi táblán, az elemzési időszakra (2025-01 → 2026-09).

Megjelöli a regresszióhoz nem alkalmas napokat (hétvége, munkaszüneti nap, csonka nap,
hibás PDA-lefedettség, forgalom nélküli nap), grafikonokat készít és kiírja a hajtóerők
korrelációját és VIF-értékét (mennyire mozognak együtt a magyarázó változók).

Kimenet: output/feltaro/*.png, output/feltaro/feltaro.xlsx
Futtatás: uv run python src/feltaro.py  (előtte: src/napi_tabla.py)
"""
import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
from statsmodels.stats.outliers_influence import variance_inflation_factor
from statsmodels.tools import add_constant

import config as cfg

ARANY, ANTRACIT, SZURKE = "#C89B43", "#282828", "#9A9A9A"
HAJTOEROK = ["kiszedett_sor", "beerkezo_sor", "furgon"]
KI = cfg.OUTPUT / "feltaro"


def jelolesek(t: pd.DataFrame) -> pd.DataFrame:
    """Minden naphoz kizárási okok. Egy nap akkor megy a regresszióba, ha nincs oka."""
    t = t.copy()
    munkanap = (t.het_napja <= 5) & ~t.munkaszuneti_nap
    median_ora = t.loc[munkanap, "raktar_ora"].median()
    t["pda_lefedettseg"] = t.pda_ora / t.ora_raktaros.where(t.ora_raktaros > 0)

    okok = {
        "hetvege": t.het_napja >= 6,
        "munkaszuneti": t.munkaszuneti_nap,
        "csonka_nap": munkanap & (t.raktar_ora < 0.6 * median_ora),
        # Leltár, év végi napok: van ledolgozott óra, de alig van kiszedés
        "nincs_forgalom": munkanap & (t.kiszedett_sor < 0.25 * t.loc[munkanap, "kiszedett_sor"].median()),
        "pda_alacsony": munkanap & (t.pda_lefedettseg < 0.7),
        "pda_magas": munkanap & (t.pda_lefedettseg > 1.1),
    }
    ok = pd.DataFrame(okok)
    # Egy napnak több oka is lehet; a listában az első számít
    t["kizaras_oka"] = ok.idxmax(axis=1).where(ok.any(axis=1), "")
    t["regresszioba"] = t.kizaras_oka == ""
    return t


def abra_idosor(t: pd.DataFrame):
    mn = t[t.het_napja <= 5]
    ki = mn[~mn.regresszioba]
    fig, ax = plt.subplots(4, 1, figsize=(13, 11), sharex=True)
    sorok = [
        (["raktar_ora", "pda_ora"], "Óra / nap", ["Raktári ledolgozott óra", "PDA-óra (ebéd nélkül)"]),
        (["kiszedett_sor"], "Sor / nap", ["Kiszedett sor"]),
        (["beerkezo_sor"], "Sor / nap", ["Beérkező (WMS-ben átvett) sor"]),
        (["furgon"], "Furgon / nap", ["Rakodott furgon"]),
    ]
    for a, (cols, ylab, nevek) in zip(ax, sorok):
        for c, nev, szin in zip(cols, nevek, [ANTRACIT, ARANY]):
            a.plot(mn.index, mn[c], lw=0.8, color=szin, label=nev)
        a.scatter(ki.index, ki[cols[0]], s=14, color=SZURKE, zorder=3, label="kizárt nap")
        a.set_ylabel(ylab)
        a.legend(loc="upper left", fontsize=8, frameon=False)
        a.grid(alpha=0.3)
    ax[-1].xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    fig.suptitle("Napi idősorok, munkanapok (2025-01 → 2026-09)")
    fig.tight_layout()
    fig.savefig(KI / "1_napi_idosorok.png", dpi=130)
    plt.close(fig)


def abra_het_napja(r: pd.DataFrame):
    napok = ["H", "K", "Sze", "Cs", "P"]
    fig, ax = plt.subplots(1, 4, figsize=(15, 4))
    for a, (c, cim) in zip(ax, [("raktar_ora", "Raktári óra"), ("kiszedett_sor", "Kiszedett sor"),
                               ("beerkezo_sor", "Beérkező sor"), ("furgon", "Furgon")]):
        adat = [r.loc[r.het_napja == d, c] for d in range(1, 6)]
        a.boxplot(adat, tick_labels=napok, medianprops={"color": ARANY, "lw": 2})
        a.set_title(cim)
        a.grid(alpha=0.3)
    fig.suptitle("A hét napjai (csak a regresszióba kerülő napok)")
    fig.tight_layout()
    fig.savefig(KI / "2_het_napjai.png", dpi=130)
    plt.close(fig)


def abra_szoras(r: pd.DataFrame):
    fig, ax = plt.subplots(1, 3, figsize=(15, 4.5))
    for a, c in zip(ax, HAJTOEROK):
        a.scatter(r[c], r.raktar_ora, s=10, color=ANTRACIT, alpha=0.6)
        a.set_xlabel(c)
        a.set_ylabel("raktári óra / nap")
        a.set_title(f"r = {r[c].corr(r.raktar_ora):.2f}")
        a.grid(alpha=0.3)
    fig.suptitle("Napi raktári óra a hajtóerők függvényében")
    fig.tight_layout()
    fig.savefig(KI / "3_ora_vs_hajtoerok.png", dpi=130)
    plt.close(fig)


def main():
    KI.mkdir(parents=True, exist_ok=True)
    t = pd.read_parquet(cfg.DATA / "napi.parquet").loc[cfg.ELEMZES_TOL:cfg.ELEMZES_IG]
    t = jelolesek(t)
    r = t[t.regresszioba]

    abra_idosor(t)
    abra_het_napja(r)
    abra_szoras(r)

    # Korreláció és VIF a hajtóerőkre (a regresszió előkészítése)
    korr = r[["raktar_ora", "pda_ora"] + HAJTOEROK].corr().round(2)
    X = add_constant(r[HAJTOEROK])
    vif = pd.Series([variance_inflation_factor(X.values, i) for i in range(1, X.shape[1])],
                    index=HAJTOEROK, name="VIF").round(2)

    kizart = t[(t.het_napja <= 5) & ~t.regresszioba]
    oszlopok = ["het_napja", "kizaras_oka", "raktar_ora", "pda_ora", "pda_lefedettseg",
                "jelen_raktaros", "kiszedett_sor", "beerkezo_sor", "furgon"]
    with pd.ExcelWriter(KI / "feltaro.xlsx") as xw:
        kizart[oszlopok].to_excel(xw, sheet_name="kizart_munkanapok")
        r[HAJTOEROK + ["raktar_ora", "pda_ora", "jelen_raktaros"]].describe().to_excel(xw, sheet_name="leiro_stat")
        korr.to_excel(xw, sheet_name="korrelacio")
        vif.to_excel(xw, sheet_name="vif")

    print(f"Napok: {len(t)} · munkanap: {(t.het_napja <= 5).sum()} · regresszióba: {len(r)}")
    print("Kizárt munkanapok oka:", kizart.kizaras_oka.value_counts().to_dict())
    print("\nKorreláció:\n", korr.to_string())
    print("\nVIF (5 felett gond):\n", vif.to_string())
    print("\nKizárt munkanapok:\n", kizart[oszlopok].round(2).to_string())


if __name__ == "__main__":
    main()
