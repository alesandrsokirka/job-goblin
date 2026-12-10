"""Cover letter files (PDF and Word) to attach to employer applications."""
import datetime as dt
import io
from pathlib import Path
import re
import sys
import zipfile
from xml.sax.saxutils import escape

FONT_SETS = {
    'win32': [(Path('C:/Windows/Fonts/calibri.ttf'), Path('C:/Windows/Fonts/calibrib.ttf')),
              (Path('C:/Windows/Fonts/segoeui.ttf'), Path('C:/Windows/Fonts/segoeuib.ttf')),
              (Path('C:/Windows/Fonts/arial.ttf'), Path('C:/Windows/Fonts/arialbd.ttf'))],
    'darwin': [(Path('/System/Library/Fonts/Supplemental/Arial.ttf'), Path('/System/Library/Fonts/Supplemental/Arial Bold.ttf')),
               (Path('/Library/Fonts/Arial.ttf'), Path('/Library/Fonts/Arial Bold.ttf'))],
    'linux': [(Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'), Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'))],
}
PLAIN = {'—': '-', '–': '-', '’': "'", '‘': "'", '“': '"', '”': '"', '…': '...', '•': '-', '\u00a0': ' '}


def parts(job, note, profile, today=None):
    """Everything a letter shows, independent of file format."""
    name = str(profile.get('name') or '').strip()
    contact = [str(profile.get(k) or '').strip() for k in ('email', 'phone', 'location', 'linkedin')]
    today = today or dt.date.today()
    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', str(note or '')) if p.strip()]
    return {
        'name': name,
        'contact': ' · '.join(c for c in contact if c),
        'date': f'{today:%B} {today.day}, {today.year}',
        'recipient': ['Hiring Team', str(job.get('company') or '').strip()],
        'subject': f"Re: {str(job.get('title') or 'Open role').strip()}",
        'paragraphs': paragraphs,
        # Notes are written in the agent's voice, so no "Sincerely, <name>" signature.
        'closing': '',
    }


def filename(job, profile, ext):
    def clean(value):
        return re.sub(r'[^A-Za-z0-9 ._-]+', '', str(value or '')).strip()[:60]
    pieces = [clean(profile.get('name')) or 'Cover', 'Cover Letter', clean(job.get('company'))]
    return ' - '.join(p for p in pieces if p) + '.' + ext


def save(job, note, profile, fmt, folder=None):
    """Write the letter into the user's Downloads folder; returns the file path."""
    if fmt not in ('pdf', 'docx'):
        raise ValueError('Choose PDF or Word')
    letter = parts(job, note, profile)
    if not letter['paragraphs']:
        raise ValueError('The cover note is empty')
    data = to_pdf(letter) if fmt == 'pdf' else to_docx(letter)
    folder = Path(folder) if folder else Path.home() / 'Downloads' / 'Job Agent letters'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename(job, profile, fmt)
    path.write_bytes(data)   # one current file per company; re-saving replaces it
    return path


def _fonts():
    for regular, bold in FONT_SETS.get(sys.platform if sys.platform in FONT_SETS else 'linux', []):
        if regular.is_file() and bold.is_file():
            return regular, bold
    return None


def to_pdf(letter):
    from fpdf import FPDF

    pdf = FPDF(format='Letter')
    pdf.set_margins(25.4, 22, 25.4)
    pdf.set_auto_page_break(True, margin=22)
    pdf.set_title(letter['subject'])
    pdf.set_author(letter['name'])
    fonts = _fonts()
    if fonts:
        pdf.add_font('Body', '', str(fonts[0]))
        pdf.add_font('Body', 'B', str(fonts[1]))
        family, text = 'Body', (lambda s: s)
    else:   # built-in font: Latin-1 only
        family = 'helvetica'
        text = lambda s: ''.join(PLAIN.get(ch, ch) for ch in s).encode('latin-1', 'replace').decode('latin-1')
    pdf.add_page()
    width = pdf.epw
    if letter['name']:
        pdf.set_font(family, 'B', 17)
        pdf.multi_cell(width, 8, text(letter['name']), new_x='LMARGIN', new_y='NEXT')
    if letter['contact']:
        pdf.set_font(family, '', 9.5)
        pdf.set_text_color(90, 100, 105)
        pdf.multi_cell(width, 5, text(letter['contact']), new_x='LMARGIN', new_y='NEXT')
        pdf.set_text_color(0, 0, 0)
    pdf.ln(3)
    pdf.set_draw_color(18, 106, 96)
    pdf.set_line_width(0.4)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + width, pdf.get_y())
    pdf.ln(7)
    pdf.set_font(family, '', 11)
    pdf.multi_cell(width, 5.6, text(letter['date']), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)
    pdf.multi_cell(width, 5.6, text('\n'.join(r for r in letter['recipient'] if r)), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)
    pdf.set_font(family, 'B', 11)
    pdf.multi_cell(width, 5.6, text(letter['subject']), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)
    pdf.set_font(family, '', 11)
    for paragraph in letter['paragraphs']:
        pdf.multi_cell(width, 5.6, text(paragraph), align='L', new_x='LMARGIN', new_y='NEXT')
        pdf.ln(3.2)
    if letter['closing']:
        pdf.ln(2)
        pdf.multi_cell(width, 5.6, text(letter['closing']), new_x='LMARGIN', new_y='NEXT')
        if letter['name']:
            pdf.ln(1)
            pdf.multi_cell(width, 5.6, text(letter['name']), new_x='LMARGIN', new_y='NEXT')
    return bytes(pdf.output())


def _run(value, bold=False, size=22, color=None):
    props = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
    props += '<w:b/>' if bold else ''
    props += f'<w:color w:val="{color}"/>' if color else ''
    props += f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
    lines = str(value).split('\n')
    body = '<w:br/>'.join(f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in lines)
    return f'<w:r><w:rPr>{props}</w:rPr>{body}</w:r>'


def _para(value, after=160, **run):
    return f'<w:p><w:pPr><w:spacing w:after="{after}" w:line="276" w:lineRule="auto"/></w:pPr>{_run(value, **run)}</w:p>'


def to_docx(letter):
    body = []
    if letter['name']:
        body.append(_para(letter['name'], after=40, bold=True, size=34))
    if letter['contact']:
        body.append(_para(letter['contact'], after=80, size=19, color='5A6469'))
    body.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="8" w:space="1" w:color="126A60"/></w:pBdr>'
                '<w:spacing w:after="240"/></w:pPr></w:p>')
    body.append(_para(letter['date'], after=240))
    body.append(_para('\n'.join(r for r in letter['recipient'] if r), after=240))
    body.append(_para(letter['subject'], after=240, bold=True))
    body += [_para(p, after=200) for p in letter['paragraphs']]
    if letter['closing']:
        body.append(_para(letter['closing'], after=60))
        if letter['name']:
            body.append(_para(letter['name'], after=0))
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        + ''.join(body) +
        '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
        '<w:pgMar w:top="1250" w:right="1440" w:bottom="1250" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
        '</w:sectPr></w:body></w:document>')
    files = {
        '[Content_Types].xml': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>'),
        '_rels/.rels': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '</Relationships>'),
        'docProps/core.xml': (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:title>{escape(letter["subject"])}</dc:title><dc:creator>{escape(letter["name"])}</dc:creator>'
            '</cp:coreProperties>'),
        'word/document.xml': document,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()
