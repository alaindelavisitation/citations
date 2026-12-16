"""Sauvegarde hebdomadaire du Fichier de citations, envoyée par e-mail.

Lancée automatiquement par GitHub (.github/workflows/sauvegarde-mail.yml).
- lit toutes les fiches et le classement dans Supabase (fonction protégée par une clé)
- fabrique un fichier Excel (lignes groupées, gras / italique / souligné)
- joint aussi une copie complète au format JSON (pour tout restaurer)
- envoie le tout par Gmail

Aucun contenu de citation n'est écrit dans le journal de GitHub.

Variables (secrets GitHub) :
  SAUVEGARDE_CLE            clé d'accès à l'export (donnée par Claude)
  GMAIL_ADRESSE             adresse Gmail qui envoie (et reçoit, par défaut)
  GMAIL_MOT_DE_PASSE_APPLI  mot de passe d'application Gmail (16 lettres)
  SAUVEGARDE_DESTINATAIRE   facultatif : autre adresse de réception
"""
import datetime, html.parser, io, json, os, re, smtplib, ssl, sys, urllib.request, zipfile
from email.message import EmailMessage
from email.utils import formataddr

from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Alignment, Font

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COLS = ['rubrique', 'sous_rubrique', 'section', 'sous_section']


def config():
    txt = open(os.path.join(RACINE, 'config.js'), encoding='utf-8').read()
    url = re.search(r'SUPABASE_URL:\s*"([^"]+)"', txt).group(1).rstrip('/')
    key = re.search(r'SUPABASE_ANON_KEY:\s*"([^"]+)"', txt).group(1)
    titre = (re.search(r'TITRE:\s*"([^"]+)"', txt) or [None, 'Fichier de citations'])[1]
    return url, key, titre


def lire_donnees(url, key, cle):
    req = urllib.request.Request(url + '/rest/v1/rpc/export_sauvegarde',
                                 data=json.dumps({'p_cle': cle}).encode(),
                                 headers={'apikey': key, 'Authorization': 'Bearer ' + key,
                                          'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode('utf-8'))


# ---------- mise en forme : <b> <i> <u> -> texte enrichi Excel ----------
class _Runs(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.runs, self.b, self.i, self.u = [], 0, 0, 0

    def handle_starttag(self, tag, attrs):
        if tag in ('b', 'strong'): self.b += 1
        elif tag in ('i', 'em'): self.i += 1
        elif tag == 'u': self.u += 1
        elif tag == 'br': self.runs.append(('\n', self.b, self.i, self.u))

    def handle_endtag(self, tag):
        if tag in ('b', 'strong'): self.b = max(0, self.b - 1)
        elif tag in ('i', 'em'): self.i = max(0, self.i - 1)
        elif tag == 'u': self.u = max(0, self.u - 1)

    def handle_data(self, data):
        if data: self.runs.append((data, self.b, self.i, self.u))


def riche(h):
    if not h:
        return ''
    p = _Runs(); p.feed(h)
    if not any(b or i or u for _, b, i, u in p.runs):
        return ''.join(t for t, *_ in p.runs)
    out = CellRichText()
    for t, b, i, u in p.runs:
        out.append(TextBlock(InlineFont(rFont='Calibri', sz=11, b=bool(b) or None, i=bool(i) or None,
                                        u='single' if u else None), t))
    return out


def chemin(d):
    P = [d.get('rubrique') or '']
    for c in COLS[1:]:
        v = d.get(c) or ''
        if not v:
            break
        P.append(v)
    return tuple(P)


def excel(donnees):
    fiches, cats = donnees['citations'], donnees['categories']
    # ordre des catégories : ligne de classement, sinon position de la première fiche
    ordre = {}
    for d in fiches:
        P = chemin(d); o = d.get('ordre') if d.get('ordre') is not None else 1e7 + d['id']
        for k in range(1, len(P) + 1):
            ordre[P[:k]] = min(ordre.get(P[:k], 1e9), o)
    for c in cats:
        P = chemin(c)
        if c.get('ordre') is not None and P[0]:
            ordre[P] = c['ordre']
    arbre = {}
    for P in ordre:
        n = arbre
        for x in P:
            n = n.setdefault(x, {})
    par_chemin = {}
    for d in fiches:
        par_chemin.setdefault(chemin(d), []).append(d)

    wb = Workbook(); ws = wb.active; ws.title = 'Citations'
    ws.sheet_properties.outlinePr.summaryBelow = True
    ws.append(['Qui ?', 'Référence & renvois', 'Citation', 'Mots clefs / marqueurs', 'Date/ISBN',
               'Dans la langue originale', 'Classement'])
    for c in ws[1]:
        c.font = Font(bold=True)
    for col, w in zip('ABCDEFG', (22, 48, 90, 30, 14, 30, 40)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = 'A2'

    def emit(prefixe, noeud):
        for nom in sorted(noeud, key=lambda x: ordre.get(prefixe + (x,), 1e9)):
            P = prefixe + (nom,); L = len(P) - 1
            for d in sorted(par_chemin.get(P, []), key=lambda d: (d.get('ordre') if d.get('ordre') is not None else 1e7, d['id'])):
                ws.append([d.get('qui') or '', riche(d.get('reference')), riche(d.get('texte')), d.get('mots_cles') or '',
                           d.get('date_isbn') or '', riche(d.get('langue_originale')), ' › '.join(x for x in P if x)])
                r = ws.max_row; ws.row_dimensions[r].outlineLevel = L + 1
                for c in ws[r]:
                    c.alignment = Alignment(wrap_text=True, vertical='top')
            emit(P, noeud[nom])
            ws.append([nom or 'Sans rubrique', '', '', '', '', '', ''] if L == 0 else ['', '   › ' * (L - 1) + nom, '', '', '', '', ''])
            r = ws.max_row; ws.row_dimensions[r].outlineLevel = L
            for c in ws[r]:
                c.font = Font(bold=True, italic=L >= 2)
    emit((), arbre)

    info = wb.create_sheet('Infos')
    info.append(['Sauvegarde du', donnees.get('date', '')])
    info.append(['Fiches', len(fiches)])
    info.append(['Catégories', len(cats)])
    info.append(['Note', 'Le fichier JSON joint au même e-mail permet de tout restaurer à l’identique.'])
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()


def resume(donnees):
    c = {}
    for d in donnees['citations']:
        c[d.get('rubrique') or 'Sans rubrique'] = c.get(d.get('rubrique') or 'Sans rubrique', 0) + 1
    return '\n'.join(f'  • {k} : {v}' for k, v in sorted(c.items(), key=lambda kv: -kv[1]))


def main():
    jour = datetime.date.today().isoformat()
    url, key, titre = config()
    if '--entree' in sys.argv:                      # essai local, sans Supabase
        donnees = json.load(open(sys.argv[sys.argv.index('--entree') + 1], encoding='utf-8'))
    else:
        donnees = lire_donnees(url, key, os.environ['SAUVEGARDE_CLE'])
    n = len(donnees['citations'])
    xlsx = excel(donnees)
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr(f'sauvegarde-citations-{jour}.json', json.dumps(donnees, ensure_ascii=False))
    print(f'Sauvegarde préparée : {n} fiches, {len(donnees["categories"])} catégories.')

    if '--sortie' in sys.argv:                      # essai local : écrire les fichiers
        d = sys.argv[sys.argv.index('--sortie') + 1]
        open(os.path.join(d, f'Citations-{jour}.xlsx'), 'wb').write(xlsx)
        open(os.path.join(d, f'sauvegarde-citations-{jour}.zip'), 'wb').write(zbuf.getvalue())
        return

    exp = os.environ['GMAIL_ADRESSE'].strip()
    dest = (os.environ.get('SAUVEGARDE_DESTINATAIRE') or exp).strip()
    msg = EmailMessage()
    msg['Subject'] = f'Sauvegarde – {titre} – {jour} ({n} fiches)'
    msg['From'] = formataddr(((os.environ.get('EXPEDITEUR_NOM') or '').strip() or 'Citations du Carmel', exp)); msg['To'] = dest
    msg.set_content(f"""Bonjour,

Voici la sauvegarde hebdomadaire de votre {titre.lower()} au {jour}.

{n} fiches, réparties ainsi :
{resume(donnees)}

Pièces jointes :
  • Citations-{jour}.xlsx : toutes vos citations, avec le classement en lignes groupées, le gras et l'italique.
  • sauvegarde-citations-{jour}.zip : copie complète (format JSON) qui permet de tout restaurer à l'identique.

Conservez ces e-mails : ce sont vos sauvegardes.

— Envoi automatique (GitHub)
""")
    msg.add_attachment(xlsx, maintype='application', subtype='vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                       filename=f'Citations-{jour}.xlsx')
    msg.add_attachment(zbuf.getvalue(), maintype='application', subtype='zip',
                       filename=f'sauvegarde-citations-{jour}.zip')
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, context=ssl.create_default_context()) as s:
        s.login(exp, os.environ['GMAIL_MOT_DE_PASSE_APPLI'].replace(' ', ''))
        s.send_message(msg)
    print('E-mail envoyé.')


if __name__ == '__main__':
    main()
