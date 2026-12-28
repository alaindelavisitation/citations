"""Envois programmés de citations par e-mail (« Partager et méditer »).

Lancé chaque heure par GitHub (.github/workflows/envois.yml).
Pour chaque envoi actif dont c'est le jour et l'heure (heure de Paris) :
  - choisit pour chaque destinataire une ou plusieurs citations jamais envoyées à cette personne
    (au hasard ou dans l'ordre), dans la source choisie : catégories, une liste ou des auteurs ;
    si plusieurs catégories sont cochées, une citation par catégorie (les moins récemment servies d'abord) ;
  - si « selon la liturgie » est demandé, prend d'abord une citation liée aux lectures de la messe
    (du jour ou du dimanche suivant, d'après l'AELF), cherchée dans tout le fichier ;
  - envoie un e-mail à chacun (jamais de copie groupée), avec un lien de désinscription ;
  - prévient l'éditeur quand une personne a reçu toutes les citations de la source.
Traite aussi les demandes d'« essai » faites depuis le logiciel, et envoie l'e-mail de confirmation
aux personnes qui se sont inscrites elles-mêmes (inscription.html ; base : outils/inscription-libre.sql).

Aucun contenu de citation ni aucune adresse n'est écrit dans le journal de GitHub.

Secrets GitHub utilisés : SAUVEGARDE_CLE, GMAIL_ADRESSE, GMAIL_MOT_DE_PASSE_APPLI.
  GMAIL_ADRESSE peut être un compte Gmail créé exprès pour les envois (adresse « no reply »).
Facultatifs :
  EXPEDITEUR_NOM     nom affiché comme expéditeur (variable GitHub ; par défaut « Citations du Carmel ») ;
  EDITEUR_ADRESSE    où envoyer les essais et les avis à l'éditeur (secret ; par défaut GMAIL_ADRESSE).
"""
import calendar, datetime, html, json, os, random, re, smtplib, ssl, sys, unicodedata, urllib.error, urllib.request
from email.message import EmailMessage
from email.utils import formataddr
from zoneinfo import ZoneInfo

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARIS = ZoneInfo('Europe/Paris')
SITE = 'https://alaindelavisitation.github.io/citations/'


# ---------- accès aux données ----------
def config():
    txt = open(os.path.join(RACINE, 'config.js'), encoding='utf-8').read()
    url = re.search(r'SUPABASE_URL:\s*"([^"]+)"', txt).group(1).rstrip('/')
    key = re.search(r'SUPABASE_ANON_KEY:\s*"([^"]+)"', txt).group(1)
    return url, key


def rpc(url, key, fn, payload):
    req = urllib.request.Request(f'{url}/rest/v1/rpc/{fn}', data=json.dumps(payload).encode(),
                                 headers={'apikey': key, 'Authorization': 'Bearer ' + key,
                                          'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=120) as r:
        body = r.read().decode('utf-8')
        return json.loads(body) if body else None


# ---------- références bibliques (mêmes règles que le logiciel) ----------
def norm(s):
    s = unicodedata.normalize('NFD', str(s or ''))
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn').lower().replace('’', "'")


def bkey(s):
    return re.sub(r'[\s.]', '', norm(s))


INDEX = open(os.path.join(RACINE, 'index.html'), encoding='utf-8').read()
_books = INDEX[INDEX.index('const BOOKS=['):]
_books = _books[:_books.index('];')]
BOOK_KEY = {}
for i, (ab, name, alts) in enumerate(re.findall(r"\['([^']+)','([^']+)','([^']*)'\]", _books)):
    BOOK_KEY.setdefault(bkey(ab), i)
    for a in alts.split():
        BOOK_KEY.setdefault(a, i)
PS = BOOK_KEY.get('ps')


def parse_ref(ref):
    m = re.match(r'^((?:[1-3]\s?)?[A-Za-zÀ-ÿ]+)\.?\s*(.*)$', str(ref or '').strip())
    if not m:
        return None
    idx = BOOK_KEY.get(bkey(m.group(1)))
    if idx is None:
        return None
    rest = re.sub(r'\s+', ' ', re.sub(r'[a-d](?=[\s.,;\-–]|$)', '', m.group(2)))
    spans = []
    for seg in rest.split(';'):
        seg = seg.strip()
        cm = re.match(r'^(\d+)\s*(?:\((\d+)\))?\s*(?:[,:]\s*(.*))?$', seg)
        if not cm:
            continue
        chs = [int(cm.group(1))] + ([int(cm.group(2))] if cm.group(2) else [])
        vs = cm.group(3)
        if not vs:
            spans += [(c * 1000, c * 1000 + 999) for c in chs]
            continue
        cr = re.match(r'^(\d+)(\s+[-–]\s+|\s*[-–]\s*)(\d+)\s*,\s*(\d+)', vs)
        if cr and (re.search(r'\s', cr.group(2)) or (chs[0] < int(cr.group(3)) <= chs[0] + 3 and int(cr.group(4)) < int(cr.group(1)))):
            spans += [(c * 1000 + int(cr.group(1)), int(cr.group(3)) * 1000 + int(cr.group(4))) for c in chs]
            continue
        for r in re.split(r'[.,]', vs):
            v = re.match(r'^(\d+)(?:\s*[-–]\s*(\d+))?', r.strip())
            if v:
                spans += [(c * 1000 + int(v.group(1)), c * 1000 + int(v.group(2) or v.group(1))) for c in chs]
    return (idx, spans) if spans else None


def _table(name):
    m = re.search(r'const ' + name + r'=`([^`]*)`', INDEX)
    return m.group(1) if m else ''


SYNOPSE = [[p for p in (parse_ref(r) for r in l.split('|')) if p] for l in _table('SYNOPSE').split('\n') if l.strip()]
PERI = [p for row in SYNOPSE for p in row] + [p for p in (parse_ref(r) for r in _table('PERI_EXTRA').split('|')) if p]


def ovl(A, B):
    return any(a <= e and c <= b for a, b in A for c, e in B)


def whole(spans):
    return all(a % 1000 == 0 and b % 1000 == 999 for a, b in spans)


def parallels(p):
    out = []
    for row in SYNOPSE:
        if any(x[0] == p[0] and ovl(x[1], p[1]) for x in row):
            out += [x for x in row if not (x[0] == p[0] and ovl(x[1], p[1]))]
    return out


def episode(p):
    if p[0] == PS:
        return [(a // 1000 * 1000, a // 1000 * 1000 + 999) for a, _ in p[1]]
    hit = [x for x in PERI if x[0] == p[0] and ovl(x[1], p[1])]
    if hit:
        return [s for x in hit for s in x[1]]
    return [(max(a // 1000 * 1000 + 1, a - 5), b + 5) for a, b in p[1]]


REFRX = re.compile(r'(?:^|[\s(\[;/])((?:[1-3]\s?)?[A-ZÉ][a-zé]{0,11})\.?\s?(\d{1,3})\s?[,.:]\s?(\d{1,3})(?:\s?[-–]\s?(\d{1,3}))?')


def plain(h):
    t = re.sub(r'<br\s*/?>', '\n', str(h or ''))
    return html.unescape(re.sub(r'<[^>]+>', '', t))


def refs_of(c):
    out = []
    qui = str(c.get('qui') or '')
    if norm(c.get('rubrique')) in ('ecriture sainte', 'at', 'nt', 'bible') or re.match(r'^\s*(?:[1-3]\s?)?[A-Za-zÀ-ÿ]+\.?\s*\d', qui):
        m0 = re.search(r'(?:(?<=\s)|^)(?:[1-3]\s?)?[A-Za-zÀ-ÿ]+\.?\s*\d', qui)
        p = parse_ref(qui[m0.start():]) if m0 else None
        if p:
            out.append((p[0], p[1], True))
    for r in re.split(r'\s*;\s*', c.get('autres_passages') or ''):   # autres passages bibliques de la fiche
        p = parse_ref(r) if r.strip() else None
        if p:
            out.append((p[0], p[1], True))
    for m in REFRX.finditer(plain(c.get('texte')) + ' ' + plain(c.get('reference'))):
        idx = BOOK_KEY.get(bkey(m.group(1)))
        if idx is None:
            continue
        ch, v1 = int(m.group(2)), int(m.group(3))
        v2 = int(m.group(4)) if m.group(4) else v1
        if v2 >= v1:
            out.append((idx, [(ch * 1000 + v1, ch * 1000 + v2)], False))
    return out


def niveau_liturgie(c, lectures):
    """1 versets lus, 2 parallèles, 3 même épisode, 4 cité en passant ; 0 = sans rapport."""
    best = 0
    for idx, spans, own in refs_of(c):
        if whole(spans):
            continue
        for p, par, ep in lectures:
            l = 0
            if idx == p[0] and ovl(spans, p[1]):
                l = 1
            elif any(q[0] == idx and ovl(q[1], spans) for q in par):
                l = 2
            elif idx == p[0] and ovl(spans, ep):
                l = 3
            if l:
                l = l if own else 4
                best = l if not best else min(best, l)
    return best


def lectures_du(date):
    d = date.isoformat()
    j = None
    try:
        with urllib.request.urlopen(f'https://api.aelf.org/v1/messes/{d}/france', timeout=30) as r:
            j = json.load(r)
    except Exception:
        try:
            j = json.load(open(os.path.join(RACINE, 'lectures.json'), encoding='utf-8')).get(d)
        except Exception:
            j = None
    out = []
    for ms in (j or {}).get('messes', []):
        for l in ms.get('lectures', []):
            p = parse_ref(l.get('ref'))
            if p:
                out.append((p, parallels(p), episode(p)))
    return out


# ---------- choix des citations ----------
def chemin(c):
    return [c.get(k) or '' for k in ('rubrique', 'sous_rubrique', 'section', 'sous_section')]


def source_de(e, cites, items, cat_rang):
    s = e.get('source') or 'cats'
    if s == 'liste':
        rang = {i['citation_id']: i['ordre'] for i in items if i['liste_id'] == e.get('liste_id')}
        L = [c for c in cites if c['id'] in rang]
        L.sort(key=lambda c: rang[c['id']])
        return L
    if s == 'auteurs':
        A = {norm(a) for a in (e.get('auteurs') or [])}
        L = [c for c in cites if norm(c.get('qui')) in A]
    else:
        inc = [p for p in (e.get('cats') or []) if p]
        exc = [p for p in (e.get('exclus') or []) if p]

        def dedans(ch):   # la catégorie cochée ou décochée la plus précise l'emporte
            best, ok = -1, False
            for p, v in [(p, True) for p in inc] + [(p, False) for p in exc]:
                if ch[:len(p)] == p and len(p) > best:
                    best, ok = len(p), v
            return ok
        L = [c for c in cites if dedans(chemin(c)) or any(dedans(list(p) + [''] * (4 - len(p))) for p in (c.get('autres_places') or []) if p)]

    def cle(c):
        ch = chemin(c)
        return tuple(cat_rang.get(tuple(ch[:k + 1]), 9e9) for k in range(4)) + (c.get('ordre') or 0, c['id'])
    L.sort(key=cle)
    return L


def choisir(e, email, cites, items, cat_rang, envoyees, lectures):
    deja = envoyees.get(email.lower(), {})          # citation -> date du dernier envoi à cette personne
    maxl = int(e.get('max_len') or 0)
    lisible = lambda c: (not maxl or len(plain(c.get('texte'))) <= maxl) and plain(c.get('texte')).strip()
    ok = lambda c: c['id'] not in deja and lisible(c)
    choix = []
    if lectures:
        lv = [(niveau_liturgie(c, lectures), c) for c in cites if lisible(c)]
        lv = [x for x in lv if x[0]]
        neuves = [x for x in lv if x[1]['id'] not in deja]
        if neuves:      # de préférence une citation liée aux lectures jamais envoyée à cette personne
            b = min(x[0] for x in neuves)
            choix.append(random.choice([c for l, c in neuves if l == b]))
        elif lv:        # sinon une « ancienne » quand même : la plus pertinente, envoyée il y a le plus longtemps
            b = min(x[0] for x in lv)
            choix.append(min((c for l, c in lv if l == b), key=lambda c: deja.get(c['id'], '')))
    src = [c for c in source_de(e, cites, items, cat_rang) if ok(c) and c not in choix]
    reste = max(0, int(e.get('nb') or 1) - len(choix))
    inc = [p for p in (e.get('cats') or []) if p] if (e.get('source') or 'cats') == 'cats' else []
    if len(inc) > 1:
        # plusieurs catégories : une citation par catégorie (ex. une en Bible, une du Carmel, une en vie spirituelle)
        def groupe(c):
            for ch in [chemin(c)] + [list(q) + [''] * (4 - len(q)) for q in (c.get('autres_places') or []) if q]:
                m = [i for i, p in enumerate(inc) if ch[:len(p)] == p]
                if m:
                    return max(m, key=lambda i: len(inc[i]))   # la catégorie cochée la plus précise
            return None
        G = {}
        for c in src:
            G.setdefault(groupe(c), []).append(c)
        servis = {groupe(c) for c in choix}
        # dernier envoi à cette personne dans chaque catégorie : les catégories servies il y a le plus longtemps d'abord
        dernier = {}
        for c in cites:
            if c['id'] in deja:
                g = groupe(c)
                dernier[g] = max(dernier.get(g, ''), deja[c['id']])
        while reste and any(G.values()):
            gs = [g for g in G if G[g]]
            libres = [g for g in gs if g not in servis] or gs
            random.shuffle(libres)
            g = min(libres, key=lambda g: dernier.get(g, ''))
            c = G[g].pop(0) if e.get('ordre') == 'classement' else G[g].pop(random.randrange(len(G[g])))
            choix.append(c); servis.add(g); reste -= 1
            if len(servis) >= len(gs):
                servis = set()   # chaque catégorie a eu sa citation : on recommence un tour
        lit = choix[:1] if lectures and choix and choix[0] not in src else []
        choix = lit + sorted(choix[len(lit):], key=lambda c: 99 if groupe(c) is None else groupe(c))
    elif e.get('ordre') == 'classement':
        choix += src[:reste]
    else:
        choix += random.sample(src, min(reste, len(src)))
    return choix, len(src)


# ---------- e-mail ----------
def html_citation(h):
    t = str(h or '')
    t = re.sub(r'<(?!/?(b|i|u|br)\b)[^>]*>', '', t)
    return t.replace('\n', '<br>')


def fabriquer(e, cits, jeton, essai=False):
    intro = html.escape(e.get('intro') or '').replace('\n', '<br>')
    sign = html.escape(e.get('signature') or '').replace('\n', '<br>')
    blocs, txt = [], []
    for c in cits:
        ref = html_citation(c.get('reference'))
        blocs.append(f'''<div style="margin:22px 0;padding:0 0 0 18px;border-left:3px solid #b08a2e">
<div style="font:16px/1.5 Georgia,'Times New Roman',serif;color:#1d1b16;text-align:justify">{html_citation(c.get('texte'))}</div>
<div style="margin-top:10px;font:14px/1.4 Georgia,serif;color:#444"><b>{html.escape(c.get('qui') or '')}</b>{(' — ' + ref) if ref else ''}</div></div>''')
        txt.append(plain(c.get('texte')).strip() + '\n— ' + (c.get('qui') or '') + ((', ' + plain(c.get('reference'))) if c.get('reference') else ''))
    lien = f'{SITE}desinscription.html?j={jeton}' if jeton else SITE + 'desinscription.html'
    corps = f'''<!doctype html><html lang="fr"><body style="margin:0;background:#f6f3ec">
<div style="max-width:620px;margin:0 auto;padding:28px 22px;background:#fffdf8">
{('<div style="font:16px/1.5 Georgia,serif;color:#333;margin-bottom:6px">' + intro + '</div>') if intro else ''}
{''.join(blocs)}
{('<div style="font:16px/1.5 Georgia,serif;color:#333;margin-top:18px">' + sign + '</div>') if sign else ''}
<div style="margin-top:34px;padding-top:12px;border-top:1px solid #e4dccb;font:12px/1.5 Arial,sans-serif;color:#888">
{'<b>Ceci est un essai : ce message n’est envoyé qu’à vous.</b><br>' if essai else ''}
Vous recevez ces citations car votre adresse est inscrite à « {html.escape(e.get('nom') or '')} ».
Message automatique : merci de ne pas y répondre.
<a href="{lien}" style="color:#888">Ne plus recevoir ces envois</a>.</div></div></body></html>'''
    texte = ((e.get('intro') or '') + '\n\n' if e.get('intro') else '') + '\n\n'.join(txt) + \
        ('\n\n' + e.get('signature') if e.get('signature') else '') + f'\n\n—\nMessage automatique : merci de ne pas y répondre.\nNe plus recevoir ces envois : {lien}'
    return corps, texte, lien


NOM_EXP = (os.environ.get('EXPEDITEUR_NOM') or '').strip() or 'Citations du Carmel'


def envoyer(smtp, exp, dest, objet, corps, texte, lien):
    msg = EmailMessage()
    msg['From'], msg['To'], msg['Subject'] = formataddr((NOM_EXP, exp)), dest, objet
    msg['Auto-Submitted'] = 'auto-generated'
    if lien:
        msg['List-Unsubscribe'] = f'<{lien}>'
    msg.set_content(texte)
    msg.add_alternative(corps, subtype='html')
    smtp.send_message(msg)


def refus_individuel(x):
    """Vrai si l'erreur ne concerne que ce destinataire : on peut continuer avec les suivants."""
    return isinstance(x, (smtplib.SMTPRecipientsRefused, smtplib.SMTPNotSupportedError, ValueError))


# ---------- inscriptions libres ----------
def inscriptions_en_attente(url, key, cle):
    try:
        return rpc(url, key, 'inscriptions_a_confirmer', {'p_cle': cle}) or []
    except urllib.error.HTTPError as x:
        if x.code != 404:   # 404 : outils/inscription-libre.sql n'a pas encore été passé dans Supabase
            print('Inscriptions : lecture impossible, code', x.code)
        return []


def confirmer(smtp, exp, i):
    lien = f"{SITE}inscription.html?j={i['jeton']}"
    texte = (f"Bonjour,\n\nUne inscription à « {i['envoi']} » (citations par e-mail) a été demandée pour cette adresse.\n\n"
             f"Pour la confirmer, ouvrez ce lien (valable 7 jours) :\n{lien}\n\n"
             "Si vous n’avez rien demandé, ignorez ce message : vous ne recevrez rien d’autre.\n\n"
             "Message automatique : merci de ne pas y répondre.")
    corps = f'''<!doctype html><html lang="fr"><body style="margin:0;background:#f6f3ec">
<div style="max-width:620px;margin:0 auto;padding:28px 22px;background:#fffdf8;font:16px/1.5 Georgia,serif;color:#1d1b16">
<p>Bonjour,</p><p>Une inscription à « {html.escape(i['envoi'])} » (citations par e-mail) a été demandée pour cette adresse.</p>
<p><a href="{lien}" style="display:inline-block;padding:10px 18px;border-radius:8px;background:#1d3a6b;color:#fff;text-decoration:none">Confirmer mon inscription</a></p>
<p>Ce lien est valable 7 jours. Si vous n’avez rien demandé, ignorez ce message : vous ne recevrez rien d’autre.</p>
<p style="font:12px/1.5 Arial,sans-serif;color:#888">Message automatique : merci de ne pas y répondre.</p></div></body></html>'''
    envoyer(smtp, exp, i['email'], 'Confirmez votre inscription', corps, texte, None)


# ---------- programme principal ----------
def due(e, now):
    today = now.date()
    if not e.get('actif'):
        return False
    if e.get('debut') and today < datetime.date.fromisoformat(e['debut']):
        return False
    if e.get('fin') and today > datetime.date.fromisoformat(e['fin']):
        return False
    if e.get('dernier_envoi') == today.isoformat() or now.hour < int(e.get('heure') or 0):
        return False
    if e.get('freq') == 'mois':
        last = calendar.monthrange(today.year, today.month)[1]
        return today.day == min(int(e.get('jour_mois') or 1), last)
    return today.isoweekday() in (e.get('jours') or [])


def main():
    cle = os.environ.get('SAUVEGARDE_CLE', '').strip()
    exp = os.environ.get('GMAIL_ADRESSE', '').strip()
    mdp = os.environ.get('GMAIL_MOT_DE_PASSE_APPLI', '').replace(' ', '').strip()
    if not (cle and exp and mdp):
        sys.exit('Secrets manquants (SAUVEGARDE_CLE, GMAIL_ADRESSE, GMAIL_MOT_DE_PASSE_APPLI).')
    edit = (os.environ.get('EDITEUR_ADRESSE') or exp).strip()
    url, key = config()
    D = rpc(url, key, 'envois_donnees', {'p_cle': cle})
    now = datetime.datetime.now(PARIS)
    envois = D['envois']
    a_faire = [e for e in envois if due(e, now)]
    essais = [e for e in envois if e.get('essai')]
    attente = inscriptions_en_attente(url, key, cle)
    if not a_faire and not essais and not attente:
        print('Rien à envoyer à', now.strftime('%H:%M'))
        return
    cites = D['citations']
    items = D['liste_items']
    cat_rang = {}
    for k in D['categories']:
        ch = [k.get(c) or '' for c in ('rubrique', 'sous_rubrique', 'section', 'sous_section')]
        while ch and not ch[-1]:
            ch.pop()
        if ch:
            cat_rang[tuple(ch)] = k.get('ordre') or 0
    envoyees = {}
    for l in D['log']:
        dd = envoyees.setdefault(l['email'].lower(), {})
        dd[l['citation_id']] = max(dd.get(l['citation_id'], ''), l.get('le') or '')
    dests = D['destinataires']
    lect_cache = {}

    def lectures_pour(e):
        if e.get('liturgie') == 'jour':
            d = now.date()
        elif e.get('liturgie') == 'dimanche':
            d = now.date() + datetime.timedelta(days=(6 - now.date().weekday()) % 7)
        else:
            return []
        if d not in lect_cache:
            lect_cache[d] = lectures_du(d)
        return lect_cache[d]

    log, maj, prevenus, confirmes, refuses, n_env = [], [], [], [], [], 0
    panne = None      # erreur générale (connexion coupée, quota Gmail atteint…) : on s'arrête, mais on note ce qui est parti
    ctx = ssl.create_default_context()
    try:
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, context=ctx) as smtp:
            smtp.login(exp, mdp)
            for e in essais:
                cits, _ = choisir(e, '', cites, items, cat_rang, {}, lectures_pour(e))
                if cits:
                    corps, texte, lien = fabriquer(e, cits, None, essai=True)
                    envoyer(smtp, exp, edit, '[Essai] ' + (e.get('objet') or ''), corps, texte, lien)
                else:
                    envoyer(smtp, exp, edit, '[Essai] ' + (e.get('objet') or ''), '<p>La source de cet envoi ne contient aucune citation.</p>',
                            'La source de cet envoi ne contient aucune citation.', SITE)
                maj.append({'id': e['id'], 'essai_fait': True})
            for e in a_faire:
                lect = lectures_pour(e)
                partis = 0
                try:
                    for d in [d for d in dests if d['envoi_id'] == e['id'] and d.get('actif')]:
                        cits, restant = choisir(e, d['email'], cites, items, cat_rang, envoyees, lect)
                        if not cits:
                            if not d.get('fin_stock_prevenu'):
                                qui = (d.get('nom') or '') + f" <{d['email']}>"
                                msg = (f"Bonjour,\n\nL’envoi « {e.get('nom')} » n’a plus de citation à proposer à {qui} : "
                                       "cette personne a déjà reçu toutes les citations de la source choisie.\n\n"
                                       "Ajoutez des citations à la source, élargissez-la (autres catégories, autres auteurs, "
                                       f"autre liste), ou retirez cette personne de l’envoi.\n\n{SITE}")
                                envoyer(smtp, exp, edit, f"Envoi « {e.get('nom')} » : plus de citation pour {d.get('nom') or d['email']}",
                                        '<p>' + html.escape(msg).replace('\n', '<br>') + '</p>', msg, SITE)
                                prevenus.append({'id': d['id'], 'prevenu': True})
                            continue
                        corps, texte, lien = fabriquer(e, cits, d['jeton'])
                        try:
                            envoyer(smtp, exp, formataddr((d.get('nom') or '', d['email'])), e.get('objet') or 'Une pensée', corps, texte, lien)
                        except Exception as x:
                            if not refus_individuel(x):
                                raise
                            refuses.append(f"{d['email']} (« {e.get('nom')} »)")
                            continue
                        partis += 1
                        if d.get('fin_stock_prevenu'):
                            prevenus.append({'id': d['id'], 'prevenu': False})
                        for c in cits:
                            log.append({'envoi_id': e['id'], 'email': d['email'].lower(), 'citation_id': c['id']})
                            envoyees.setdefault(d['email'].lower(), {})[c['id']] = now.isoformat()
                except Exception:
                    # Si une partie des messages est partie, l'envoi compte comme fait : personne ne le recevra deux fois.
                    if partis:
                        maj.append({'id': e['id'], 'dernier_envoi': now.date().isoformat()})
                    raise
                finally:
                    n_env += partis
                maj.append({'id': e['id'], 'dernier_envoi': now.date().isoformat()})
            for i in attente:
                try:
                    confirmer(smtp, exp, i)
                except Exception as x:
                    if not refus_individuel(x):
                        raise
                confirmes.append(i['id'])     # une adresse refusée n'est pas réessayée
            if refuses:
                msg = ('Bonjour,\n\nGmail a refusé ces adresses, qui n’ont donc rien reçu :\n' + '\n'.join(refuses) +
                       f'\n\nCorrigez-les ou retirez-les dans « Envois de citations par e-mail ».\n\n{SITE}')
                envoyer(smtp, exp, edit, 'Envois de citations : adresse refusée', '<p>' + html.escape(msg).replace('\n', '<br>') + '</p>', msg, None)
    except Exception as x:
        panne = x
    if log or maj or prevenus:
        rpc(url, key, 'envois_noter', {'p_cle': cle, 'p_log': log, 'p_envois': maj, 'p_prevenus': prevenus})
    if confirmes:
        rpc(url, key, 'inscriptions_noter', {'p_cle': cle, 'p_ids': confirmes})
    print(f'{len(a_faire)} envoi(s) à traiter, {n_env} e-mail(s) envoyé(s), {len(refuses)} adresse(s) refusée(s), '
          f'{len(essais)} essai(s), {len(confirmes)} confirmation(s) d’inscription.')
    if panne:       # le type seulement : le message d'erreur peut contenir une adresse
        sys.exit(f'Interrompu : {type(panne).__name__} {getattr(panne, "smtp_code", "")}')


if __name__ == '__main__':
    main()
