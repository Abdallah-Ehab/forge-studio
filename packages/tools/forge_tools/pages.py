"""What the pages to print have in common. They are single files without scripts."""

import html

STYLE = """
body{font:15px/1.5 system-ui,sans-serif;color:#16222b;max-width:820px;margin:2rem auto;padding:0 1rem}
h1{font-size:1.7rem;margin:0}h2{font-size:1.2rem;margin:2rem 0 .5rem;border-bottom:2px solid #16222b}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:.3rem .5rem;border-bottom:1px
solid #ccd5da;vertical-align:top}ul{padding-left:1.2rem}.box{display:inline-block;width:.9em;height:.9em;
border:1.5px solid #16222b;border-radius:2px}.step{break-inside:avoid;margin:1.2rem 0}
.step img{max-width:100%;border:1px solid #ccd5da}
.note{background:#fff3d6;padding:.5rem .8rem;border-left:4px solid #e0a021}small{color:#526570}
.dot{display:inline-block;width:.8em;height:.8em;border-radius:50%;border:1px solid #16222b;
margin-right:.35em}
svg.bb{width:100%;height:auto;break-inside:avoid}tr{break-inside:avoid}
@media print{body{margin:0;max-width:none}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""
BOX = '<span class="box"></span>'


def document(title: str, body: str) -> str:
    return (
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{html.escape(title)}</title>'
        f'<meta name="viewport" content="width=device-width"><style>{STYLE}</style>{body}</html>\n'
    )
