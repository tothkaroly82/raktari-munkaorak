"""Kiszedési tempó dolgozónként – vegyes hatású modell (2025-01 → 2026-09).

Dolgozó × nap × zóna szinten: tempó = a zónában kiszedett sor / a zóna PDA-kódján töltött óra
(a zónakód a kiszedési táblában és a PDA-naplóban ugyanaz, pl. 1_LK10). A kézi kiszedés és a
segítés nem zónához kötött, ezért itt kimarad. A vegyes modell szétválasztja a zónák közti
különbséget (rögzített hatás), a napi terhelés hatását és a dolgozók állandó különbségét
(véletlen hatás):
    log(tempó) = zóna + b·log(napi terhelés) + c·2026 + dolgozó saját szintje + zaj
Ebből látszik, mennyit számít, KI szed, és mennyire reális a 30 sor/órás 2027-es norma.

Kimenet: output/dolgozoi_modell.xlsx
Futtatás: uv run python src/dolgozoi_modell.py
"""
import numpy as np
import pandas as pd
import statsmodels.formula.api as smf

import config as cfg
from db import query
from feltaro import jelolesek

CEL_2027 = 30.0
MIN_ORA = 1.0  # ennél kevesebb óra egy zónában egy napon: nem mérhető tempó


def dolgozo_nap_zona() -> pd.DataFrame:
    sor = query(
        "select DataColectarii datum, EMPLID dolgozo, CodActivitate zona, count(*) sor from dbo.factColectari "
        "where DataColectarii between ? and ? and [Tip document] <> 'punere la locatie' and NrDoc <> 'N/A' "
        "group by DataColectarii, EMPLID, CodActivitate", [cfg.ELEMZES_TOL, cfg.ELEMZES_IG])
    ora = query(
        "select f.DataRef datum, f.CodAngajat dolgozo, f.CodActivitate zona, sum(cast(f.DurataSec as bigint)) / 3600.0 ora "
        "from dbo.factDurataActivitate f join dbo.dimActivitatiDepozit d on d.CodActivitate = f.CodActivitate "
        "where f.DataRef between ? and ? and d.GrupaActivitate in ('Kiszedes', 'Mas kisz.') "
        "group by f.DataRef, f.CodAngajat, f.CodActivitate", [cfg.ELEMZES_TOL, cfg.ELEMZES_IG])
    d = sor.merge(ora, on=["datum", "dolgozo", "zona"], how="inner")
    d["datum"] = pd.to_datetime(d.datum)
    d["ora"] = d.ora.astype(float)
    return d


def main():
    napi = jelolesek(pd.read_parquet(cfg.DATA / "napi.parquet").loc[cfg.ELEMZES_TOL:cfg.ELEMZES_IG])
    napi["terheles"] = napi.kiszedett_sor / napi.jelen_raktaros
    d = dolgozo_nap_zona().merge(napi.loc[napi.regresszioba, ["terheles"]], left_on="datum", right_index=True)
    d = d[d.ora >= MIN_ORA].assign(tempo=lambda x: x.sor / x.ora, ev2026=lambda x: (x.datum.dt.year == 2026).astype(int))
    # Kiugró megfigyelések: a tempó logaritmusa a zóna átlagától > 3 szórásnyira
    lt = np.log(d.tempo)
    z = (lt - lt.groupby(d.zona).transform("mean")) / lt.groupby(d.zona).transform("std")
    kivett = int((z.abs() > 3).sum())
    d = d[z.abs().fillna(0) <= 3]
    # Ritka zónák (< 200 megfigyelés) kimaradnak, mert a hatásuk nem becsülhető megbízhatóan
    d = d[d.groupby("zona")["sor"].transform("size") >= 200]

    m = smf.mixedlm("np.log(tempo) ~ C(zona) + np.log(terheles) + ev2026", d, groups=d["dolgozo"]).fit()
    var_dolg = float(m.cov_re.iloc[0, 0])
    icc = var_dolg / (var_dolg + m.scale)
    ci = m.conf_int().loc["np.log(terheles)"]

    # Dolgozói hatás: a dolgozó tempója a zónák és a terhelés kiszűrése után, az átlagos dolgozóhoz képest
    re = pd.Series({k: float(v.iloc[0]) for k, v in m.random_effects.items()}, name="hatas")
    n_dolg = d.groupby("dolgozo").size()
    re = re[n_dolg.reindex(re.index) >= 30]
    hatas_pct = 100 * (np.exp(re) - 1)

    # Mi lenne, ha a medián alatti dolgozók felzárkóznának a mediánhoz? (2026-os forgalom, zónamix változatlan)
    d26 = d[d.ev2026 == 1].copy()
    d26["re"] = d26.dolgozo.map(re)
    d26 = d26.dropna(subset=["re"])
    alap = d26.sor.sum() / d26.ora.sum()

    def felzarkozas(szint):
        tempo_uj = d26.tempo * np.exp(np.clip(szint - d26.re, 0, None))
        return d26.sor.sum() / (d26.sor / tempo_uj).sum()

    eredm = pd.DataFrame([{
        "megfigyeles_dolgozo_nap_zona": len(d), "dolgozo": d.dolgozo.nunique(), "zona": d.zona.nunique(),
        "kivett_kiugro": kivett,
        "terheles_rugalmassag": m.params["np.log(terheles)"], "also_95": ci.iloc[0], "felso_95": ci.iloc[1],
        "ev2026_hatas_%": 100 * (np.exp(m.params["ev2026"]) - 1),
        "dolgozok_kozti_szoras_%": 100 * (np.exp(np.sqrt(var_dolg)) - 1),
        "ICC_dolgozo_aranya": icc,
        "dolgozoi_hatas_P10_%": hatas_pct.quantile(0.1), "dolgozoi_hatas_P25_%": hatas_pct.quantile(0.25),
        "dolgozoi_hatas_P75_%": hatas_pct.quantile(0.75), "dolgozoi_hatas_P90_%": hatas_pct.quantile(0.9),
        "zonatempo_2026": alap,
        "ha_medianig_felzarkoznak": felzarkozas(re.median()),
        "ha_P75_ig_felzarkoznak": felzarkozas(re.quantile(0.75)),
    }])
    zona = (d26.groupby("zona").agg(sor=("sor", "sum"), ora=("ora", "sum"))
            .assign(tempo=lambda x: x.sor / x.ora, sor_arany=lambda x: x.sor / x.sor.sum()).sort_values("sor", ascending=False))
    with pd.ExcelWriter(cfg.OUTPUT / "dolgozoi_modell.xlsx") as xw:
        eredm.T.to_excel(xw, sheet_name="eredmeny", header=["ertek"])
        hatas_pct.sort_values().to_frame("dolgozoi_hatas_%").to_excel(xw, sheet_name="dolgozoi_hatas")
        zona.to_excel(xw, sheet_name="zonak_2026")
    print(m.summary().tables[1].loc[["np.log(terheles)", "ev2026", "Group Var"]])
    print(eredm.round(3).T.to_string())
    print(zona.round(3).to_string())


if __name__ == "__main__":
    main()
