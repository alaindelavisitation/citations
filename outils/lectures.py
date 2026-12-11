"""Copie locale des lectures de la messe (AELF) pour les 15 prochains jours.
Sert de secours si le navigateur ne peut pas interroger api.aelf.org directement."""
import json, datetime, urllib.request, pathlib, time

out, today = {}, datetime.date.today()
for k in range(-2, 15):
    d = (today + datetime.timedelta(days=k)).isoformat()
    try:
        with urllib.request.urlopen(f'https://api.aelf.org/v1/messes/{d}/france', timeout=20) as r:
            j = json.load(r)
        out[d] = {'informations': j.get('informations', {}),
                  'messes': [{'nom': m.get('nom', ''),
                              'lectures': [{'type': l.get('type'), 'ref': l.get('ref'), 'titre': l.get('titre')}
                                           for l in m.get('lectures', [])]} for m in j.get('messes', [])]}
    except Exception as e:
        print(d, 'indisponible :', e)
    time.sleep(0.5)
pathlib.Path('lectures.json').write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding='utf-8')
print(len(out), 'jours enregistrés')
