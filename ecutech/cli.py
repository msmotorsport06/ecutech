"""Interface en ligne de commande : `ecutech <commande>`."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import PRODUCT_NAME, __version__, licensing
from .core import EcuBinary
from .core import mappack as mp
from .core.checksum import autodetect
from .core.library import best_match
from .core import multimap
from .formats import xdf as xdf_fmt
from .formats import a2l as a2l_fmt
from .core.project import Project
from .core.synth import make_demo_bin
from .solutions import SOLUTIONS, REFUSED, Context, apply_result, run_operations
from .solutions.base import TRACK_NOTICE


def _project(path: str, mappack_path: str | None = None, deep: bool = True,
             thorough: bool = False, xdf_path: str | None = None,
             base_offset: int | None = None, profile: str | None = None,
             a2l_path: str | None = None, addr_offset: int | None = None) -> Project:
    p = Project.from_file(path)
    if a2l_path:
        pack = a2l_fmt.parse(a2l_path, address_offset=addr_offset)
        for w in pack.get("_warnings", []) + a2l_fmt.validate_addresses(pack, len(p.ecu.data)):
            print("  ⚠", w)
        p.apply_mappack(pack, relocate=False)
        print(f"A2L importé : {a2l_fmt.map_count(pack)} cartes "
              f"(offset d'adresse 0x{pack.get('_address_offset', 0):X})")
    elif xdf_path:
        pack = xdf_fmt.parse(xdf_path, base_override=base_offset)
        for w in pack.get("_warnings", []):
            print("  ⚠", w)
        p.apply_mappack(pack, relocate=False)
        print(f"XDF importé : {xdf_fmt.map_count(pack)} cartes définies")
    elif profile:
        from . import profiles as _profiles
        pid, _, fw = profile.partition(":")
        pack = _profiles.load(pid, ecu=_profiles._EcuView(p), select=fw or None)
        p.apply_mappack(pack, relocate=False)
        print(f"Profil « {pid} » appliqué : {len(pack['maps'])} cartes "
              f"({(pack.get('_firmware') or {}).get('idstring') or pack.get('name')}).")
    elif mappack_path:
        for line in p.apply_mappack(mp.load(mappack_path)):
            print("  ·", line)
    else:
        m = best_match(p.info)
        from . import profiles as _profiles
        applied = None
        if m:
            print(f"Profil reconnu dans la bibliothèque : {m[0].name} (score {m[2]:.2f})")
            p.apply_mappack(m[1])
        elif (applied := _profiles.auto_apply(p)):
            print(f"Profil constructeur détecté : {applied['title']} "
                  f"(firmware {applied['firmware']}, {applied['maps']} cartes).")
        elif (a2lhit := _a2l_auto(p)):
            print(f"A2L reconnu dans la bibliothèque : {a2lhit['name']} "
                  f"(EPK {a2lhit['epk']}, {a2lhit['maps']} cartes).")
        else:
            p.scan(deep=deep, thorough=thorough)
    return p


def _a2l_auto(p):
    from .core import a2l_library
    return a2l_library.auto_apply(p)


def _require(feature: str) -> None:
    if not licensing.allowed(feature):
        st = licensing.status()
        sys.exit(f"Fonction « {feature} » non incluse dans votre licence ({st.get('tier')}). "
                 f"{st.get('reason', '')}")


def cmd_info(a):
    ecu = EcuBinary.load(a.file)
    info = ecu.identify()
    for k, v in info.to_dict().items():
        if v:
            print(f"{k:14}: {v}")


def cmd_scan(a):
    p = _project(a.file, a.mappack, deep=not a.fast, thorough=a.all, xdf_path=getattr(a,'xdf',None), base_offset=getattr(a,'base_offset',None), profile=getattr(a,'profile',None), a2l_path=getattr(a,'a2l',None), addr_offset=getattr(a,'addr_offset',None))
    print(f"{len(p.maps)} cartographies")
    for m in p.maps:
        print("  " + m.summary())
    if a.out:
        _require("mappack")
        mp.save(p.export_mappack(), a.out)
        print(f"Mappack écrit : {a.out}")
    if a.csv:
        Path(a.csv).write_text(mp.export_csv(p.maps), encoding="utf-8")
        print(f"CSV écrit : {a.csv}")


def _parse_params(items):
    out = {}
    for it in items or []:
        if "=" not in it:
            sys.exit(f"Paramètre invalide : {it} (attendu clé=valeur)")
        k, v = it.split("=", 1)
        out[k] = v
    return out


def cmd_solutions(a):
    for s in SOLUTIONS.values():
        print(f"{s.id:12} {s.name} — {s.description}")
        for prm in s.all_params():
            rng = f" [{prm.min:g}..{prm.max:g}]" if prm.min is not None else ""
            ch = f" {prm.choices}" if prm.choices else ""
            print(f"    {prm.key}={prm.default}{rng}{ch} {prm.unit}  {prm.label}")
    print("\nToutes les options sans exception : --max ou -p max_mode=1 pour pousser au maximum.")
    print(f"⚑ {TRACK_NOTICE}")
    print("Non fournies (invalidation antipollution) : " + ", ".join(REFUSED.values()))


def cmd_apply(a):
    _require("solutions")
    p = _project(a.file, a.mappack, xdf_path=getattr(a,'xdf',None), base_offset=getattr(a,'base_offset',None))
    ctx = Context(p.ecu, p.info, p.maps, a.fuel or p.fuel)
    print(f"⚑ {TRACK_NOTICE}")
    params = _parse_params(a.param)
    if a.max:
        params["max_mode"] = True
    for sid in a.solution:
        if sid in REFUSED:
            sys.exit(f"{REFUSED[sid]} : non proposé (désactivation d'un système antipollution).")
        sol = SOLUTIONS.get(sid)
        if sol is None:
            sys.exit(f"Solution inconnue : {sid}. Voir `ecutech solutions`.")
        res = sol.run(ctx, params)
        print(f"\n== {sol.name} ==")
        for mod in res.modifications:
            st = mod.stats()
            print(f"  ✔ {mod.map_name}: {mod.description} ({st['cells_changed']}/{st['cells']} cellules, "
                  f"Δ {st['delta_min']:+.4g}..{st['delta_max']:+.4g})")
        for w in res.warnings:
            print(f"  ⚠ {w}")
        if not a.dry_run:
            p.checkpoint(sol.name)
            apply_result(ctx, res)
    if not a.dry_run:
        _write_output(p, a)


def _write_output(p: Project, a):
    _require("export")
    data, rep = p.build_output(fix_checksums=not a.no_checksum)
    out = a.out or str(Path(a.file).with_suffix("")) + "_ecutech.bin"
    Path(out).write_bytes(data)
    print(f"\nFichier modifié : {out}  ({len(p.diff())} zones modifiées)")
    print(f"Checksums corrigés : {rep['corrected']}")
    for w in rep["warnings"]:
        print(f"  ⚠ {w}")


def cmd_ai(a):
    _require("ai")
    from .ai import assistant
    p = _project(a.file, a.mappack)
    if a.classify:
        r = assistant.classify(p.ecu, p.info, p.maps)
        print(f"IA : {r.get('applied', 0)} cartes identifiées. {r.get('ecu_notes', '')}")
    plan = assistant.plan(p.ecu, p.info, p.maps, a.goal, a.request, max_mode=a.max)
    print(plan.get("summary", ""))
    ctx = Context(p.ecu, p.info, p.maps, p.fuel)
    res = run_operations(ctx, plan["operations"], solution_id="ai", profile="track" if a.max else "road")
    res.warnings += plan.get("warnings", [])
    for mod in res.modifications:
        print(f"  ✔ {mod.map_name}: {mod.description}")
    for w in res.warnings:
        print(f"  ⚠ {w}")
    if a.apply:
        p.checkpoint(f"IA : {a.goal}")
        apply_result(ctx, res)
        _write_output(p, a)


def cmd_diff(a):
    orig = EcuBinary.load(a.original)
    mod = EcuBinary.load(a.modified)
    ranges = mod.changed_ranges(orig.original)
    print(f"{len(ranges)} zones différentes, {sum(b - a_ for a_, b in ranges)} octets")
    if a.mappack:
        maps = mp.maps_from_pack(mp.load(a.mappack))
        for lo, hi in ranges:
            owners = [m.name for m in maps if m.address < hi and lo < m.end]
            print(f"  0x{lo:06X}-0x{hi:06X} {', '.join(owners)}")
    else:
        for lo, hi in ranges[:200]:
            print(f"  0x{lo:06X}-0x{hi:06X} ({hi - lo} o)")


def cmd_checksum(a):
    ecu = EcuBinary.load(a.file)
    blocks = autodetect(ecu)
    if not blocks:
        print("Aucun checksum global détecté automatiquement (profil ECU nécessaire).")
    for b in blocks:
        print(f"  {b.name}: 0x{b.start:X}-0x{b.end:X} stocké @0x{b.store_at:X} "
              f"{'OK' if b.verify(ecu.data) else 'FAUX'}")


def cmd_banks(a):
    p = _project(a.file, a.mappack, thorough=True)
    print(f"{len(p.banks)} groupe(s) de bancs (map switch) :")
    byid = {m.id: m for m in p.maps}
    for g in p.banks:
        names = ", ".join(byid[i].name for i in g.map_ids if i in byid)
        print(f"  [{g.kind}] {g.rows}x{g.cols} x{len(g.map_ids)} — {names}")
    sel = [m for m in p.maps if m.category == "map_switch"]
    if sel:
        print("Sélecteurs détectés : " + ", ".join(f"{m.name} @0x{m.address:X}" for m in sel))
    if not p.banks and not sel:
        print("Aucun banc alternatif ni sélecteur détecté.")


def cmd_multimap(a):
    _require("solutions")
    p = _project(a.file, a.mappack)
    print(f"⚑ {TRACK_NOTICE}")
    variants = multimap.PRESETS.get(a.preset)
    if variants is None:
        sys.exit(f"Preset inconnu : {a.preset}. Disponibles : {', '.join(multimap.PRESETS)}")
    if a.switched:
        if not p.multimap:
            sys.exit("Commutation interne indisponible : pas de profil multimap pour ce calculateur "
                     "(sélecteur + bancs). Utilisez le mode fichiers séparés.")
        res = multimap.write_switched(p, variants, max_mode=a.max)
        data, rep = p.build_output(fix_checksums=not a.no_checksum)
        out = a.out or str(Path(a.file).with_suffix("")) + "_multimap.bin"
        Path(out).write_bytes(data)
        print(f"Fichier commutable : {out} (sélecteur réglé). Checksums corrigés : {rep['corrected']}")
    else:
        res = multimap.build(p, variants, max_mode=a.max)
        outdir = Path(a.out or ".")
        outdir.mkdir(parents=True, exist_ok=True)
        for v in res.variants:
            safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in v.name)
            fn = outdir / f"{Path(a.file).stem}_{safe}.bin"
            fn.write_bytes(v.data)
            print(f"  {v.name}: {fn} ({v.changed_bytes} octets modifiés)")
    for w in res.warnings:
        print(f"  ⚠ {w}")


def cmd_xdf(a):
    pack = xdf_fmt.parse(a.xdf, base_override=a.base_offset)
    for w in pack.get("_warnings", []):
        print("  ⚠", w)
    print(f"{xdf_fmt.map_count(pack)} cartes dans « {pack.get('name','')} »")
    if a.out:
        mp.save(pack, a.out)
        print(f"Mappack écrit : {a.out}")


def cmd_a2l(a):
    pack = a2l_fmt.parse(a.a2l, address_offset=a.addr_offset)
    for w in pack.get("_warnings", []):
        print("  ⚠", w)
    print(f"{a2l_fmt.map_count(pack)} cartes dans « {pack.get('name', '')} » "
          f"(offset 0x{pack.get('_address_offset', 0):X})")
    from collections import Counter
    cats = Counter(m["category"] for m in pack["maps"])
    for k, v in cats.most_common(10):
        print(f"    {k:16} {v}")
    if a.out:
        mp.save(pack, a.out)
        print(f"Mappack écrit : {a.out}")


def cmd_a2l_lib(a):
    from .core import a2l_library
    if a.add:
        added = a2l_library.add_path(a.add)
        print(f"{len(added)} A2L ajouté(s) à la bibliothèque personnelle :")
        for e in added:
            print(f"  [{e['id']}] {e['file']}  EPK={e['epk'] or '—'}  {e['characteristics']} cartes")
        return
    entries = a2l_library.index(refresh=a.refresh)
    if a.file:
        p = Project.from_file(a.file)
        entries = a2l_library.match(a2l_library._EcuView(p))
        print(f"ECU : {p.info.manufacturer} {p.info.family} — {len(entries)} A2L en bibliothèque :")
        for e in entries:
            flag = "✔ EPK trouvé dans le .bin" if e.get("matched") else "·"
            print(f"  [{e['id']}] {flag}  {e['file']}  EPK={e['epk'] or '—'}")
    elif not entries:
        print("Bibliothèque A2L vide. Ajoutez vos fichiers : "
              "ecutech a2l-lib --add <dossier|fichier.a2l|archive.zip>")
        print(f"(dossier personnel : {a2l_library.USER_DIR})")
    else:
        print(f"{len(entries)} A2L en bibliothèque :")
        for e in entries:
            print(f"  [{e['id']}] {e['file']}  EPK={e['epk'] or '—'}  "
                  f"{e['characteristics']} cartes  ({e['source']})")


def cmd_profiles(a):
    from . import profiles as P
    if a.file:
        p = Project.from_file(a.file)
        print(f"ECU : {p.info.manufacturer} {p.info.family}\nProfils pertinents :")
        for s in P.suggestions_for(p):
            flag = "✔ signature trouvée" if s["matched"] else ("· même famille" if s["same_family"] else "·")
            fw = f" → {s['firmware']}" if s["firmware"] else ""
            print(f"  [{s['id']}] {s['title']} — {flag}{fw}")
    else:
        for s in P.available():
            print(f"  [{s['id']}] {s['title']} ({s['fmt']})\n      {s['note']}")
            for v in P.firmwares(s["id"]):
                print(f"        - {v['name']}  (sig {v.get('idstring')}, {v['maps']} cartes)")


def cmd_demo(a):
    data, truth = make_demo_bin(a.fuel)
    Path(a.out).write_bytes(data)
    print(f"Fichier de démonstration {a.fuel} : {a.out} ({len(truth)} cartes)")


def cmd_serve(a):
    import uvicorn
    from .web.server import app
    print(f"{PRODUCT_NAME} — http://{a.host}:{a.port}")
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


def cmd_license(a):
    if a.action == "keygen":
        out = licensing.keygen(a.dir)
        print(f"Clés générées dans {out}/ — GARDEZ license_private.pem SECRET. Clé publique installée.")
    elif a.action == "issue":
        print(licensing.issue(a.private_key, a.name, a.days, a.tier, a.machine))
    elif a.action == "activate":
        print(json.dumps(licensing.activate(a.key), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(licensing.status(), ensure_ascii=False, indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ecutech", description=f"{PRODUCT_NAME} v{__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("info", help="Identifier un fichier ECU")
    s.add_argument("file")
    s.set_defaults(fn=cmd_info)

    s = sub.add_parser("scan", help="Détecter les cartographies / créer un mappack")
    s.add_argument("file")
    s.add_argument("--fast", action="store_true", help="Sans scan profond")
    s.add_argument("--all", action="store_true",
                   help="Mode exhaustif : remonter un maximum de tables (8/16 bits, non identifiées)")
    s.add_argument("--mappack", help="Utiliser un mappack existant")
    s.add_argument("--xdf", help="Définition TunerPro XDF (adresses exactes)")
    s.add_argument("--base-offset", type=lambda x: int(x,0), dest="base_offset", help="Décalage de base XDF")
    s.add_argument("--profile", help="Profil constructeur embarqué, ex. ms43-stock ou ms43-stock:430069")
    s.add_argument("--a2l", help="Définition A2L (ASAP2) — Bosch EDC/ME/MED, adresses exactes")
    s.add_argument("--addr-offset", type=lambda x: int(x, 0), dest="addr_offset",
                   help="Offset soustrait des adresses A2L (ex. 0x80000000 TriCore)")
    s.add_argument("--out", help="Écrire le mappack (.ecumap)")
    s.add_argument("--csv", help="Exporter la liste en CSV")
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("solutions", help="Lister les solutions automatiques")
    s.set_defaults(fn=cmd_solutions)

    s = sub.add_parser("apply", help="Appliquer une ou plusieurs solutions")
    s.add_argument("file")
    s.add_argument("solution", nargs="+", help=", ".join(SOLUTIONS))
    s.add_argument("-p", "--param", action="append", help="clé=valeur")
    s.add_argument("--mappack")
    s.add_argument("--fuel", choices=["petrol", "diesel"])
    s.add_argument("--out")
    s.add_argument("--no-checksum", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--max", action="store_true", help="Pousser au maximum (profil piste)")
    s.set_defaults(fn=cmd_apply)

    s = sub.add_parser("ai", help="Plan de modification par IA (Claude)")
    s.add_argument("file")
    s.add_argument("goal", help="ex. 'stage 1', 'pops and bangs doux'")
    s.add_argument("--request", help="Précisions libres")
    s.add_argument("--classify", action="store_true", help="Identifier d'abord les cartes par IA")
    s.add_argument("--max", action="store_true", help="Pousser au maximum (profil piste)")
    s.add_argument("--mappack")
    s.add_argument("--apply", action="store_true")
    s.add_argument("--out")
    s.add_argument("--no-checksum", action="store_true")
    s.set_defaults(fn=cmd_ai)

    s = sub.add_parser("diff", help="Comparer deux fichiers")
    s.add_argument("original")
    s.add_argument("modified")
    s.add_argument("--mappack")
    s.set_defaults(fn=cmd_diff)

    s = sub.add_parser("checksum", help="Détecter / vérifier les checksums")
    s.add_argument("file")
    s.set_defaults(fn=cmd_checksum)

    s = sub.add_parser("a2l", help="Importer/convertir une définition A2L (Bosch EDC/ME/MED…) en mappack")
    s.add_argument("a2l")
    s.add_argument("--addr-offset", type=lambda x: int(x, 0), dest="addr_offset",
                   help="Offset soustrait des adresses (ex. 0x80000000 TriCore)")
    s.add_argument("--out", help="Écrire le mappack (.ecumap)")
    s.set_defaults(fn=cmd_a2l)

    s = sub.add_parser("profiles", help="Lister les profils constructeur embarqués (MS43…)")
    s.add_argument("file", nargs="?", help="Binaire ECU : afficher les profils pertinents")
    s.set_defaults(fn=cmd_profiles)

    s = sub.add_parser("a2l-lib", help="Bibliothèque A2L : indexer/associer tous vos A2L")
    s.add_argument("file", nargs="?", help="Binaire ECU : A2L pertinents (EPK trouvé)")
    s.add_argument("--add", help="Ajouter un .a2l, un dossier d'A2L, ou un .zip")
    s.add_argument("--refresh", action="store_true", help="Reconstruire l'index")
    s.set_defaults(fn=cmd_a2l_lib)

    s = sub.add_parser("xdf", help="Importer/convertir une définition TunerPro XDF en mappack")
    s.add_argument("xdf")
    s.add_argument("--base-offset", type=lambda x: int(x, 0), dest="base_offset")
    s.add_argument("--out", help="Écrire le mappack (.ecumap)")
    s.set_defaults(fn=cmd_xdf)

    s = sub.add_parser("banks", help="Détecter les map switch / bancs alternatifs")
    s.add_argument("file")
    s.add_argument("--mappack")
    s.set_defaults(fn=cmd_banks)

    s = sub.add_parser("multimap", help="Générer plusieurs cartographies (fichiers séparés ou commutation interne)")
    s.add_argument("file")
    s.add_argument("preset", nargs="?", default="road_track", help=", ".join(multimap.PRESETS))
    s.add_argument("--switched", action="store_true", help="Un seul fichier commutable (ECU compatible)")
    s.add_argument("--max", action="store_true", help="Variantes poussées au maximum (piste)")
    s.add_argument("--mappack")
    s.add_argument("--out", help="Dossier de sortie (séparés) ou fichier (commuté)")
    s.add_argument("--no-checksum", action="store_true")
    s.set_defaults(fn=cmd_multimap)

    s = sub.add_parser("demo", help="Générer un fichier ECU de démonstration")
    s.add_argument("out")
    s.add_argument("--fuel", choices=["petrol", "diesel"], default="petrol")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser("serve", help="Lancer l'interface graphique (navigateur)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8600)
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("license", help="Gestion des licences")
    s.add_argument("action", choices=["status", "activate", "keygen", "issue"])
    s.add_argument("key", nargs="?")
    s.add_argument("--dir", default="vendor_keys")
    s.add_argument("--private-key", default="vendor_keys/license_private.pem")
    s.add_argument("--name", default="Client")
    s.add_argument("--days", type=int, default=365)
    s.add_argument("--tier", choices=list(licensing.TIERS), default="pro")
    s.add_argument("--machine")
    s.set_defaults(fn=cmd_license)

    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except Exception as e:  # message clair pour l'utilisateur
        if getattr(a, "cmd", "") == "ai":
            from .ai import AIUnavailable
            if isinstance(e, AIUnavailable):
                sys.exit(f"IA indisponible : {e}")
        raise


if __name__ == "__main__":
    main()
