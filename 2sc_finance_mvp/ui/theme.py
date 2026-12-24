import base64, os
import streamlit as st
_ROOT = os.path.dirname(os.path.dirname(__file__))

def _svg(name):
    with open(os.path.join(_ROOT, "assets", name), "rb") as f:
        return "data:image/svg+xml;base64," + base64.b64encode(f.read()).decode()

def _tokens():
    with open(os.path.join(_ROOT, "ui", "web", "tokens.css"), encoding="utf-8") as f:
        return f.read()

# Page styling. Colours and type come from ui/web/tokens.css, shared with the components.
CSS = """<style>
@import url('https://fonts.googleapis.com/css2?family=Poppins:wght@400;600;800&family=Cormorant+Garamond:ital,wght@1,300&family=IBM+Plex+Mono:wght@400&display=swap');
""" + _tokens() + """
html,body,[class*="css"],.stApp{font-family:var(--pop)}
.stApp{background:var(--cream);color:var(--ink)}
h1,h2,h3{font-family:var(--pop)!important;letter-spacing:-.035em;color:var(--dark)}
em.ss{font:italic 300 1.06em var(--ser);color:var(--clay);letter-spacing:0}
:focus-visible{outline:2px solid var(--clay)!important;outline-offset:3px}
/* sidebar */
[data-testid="stSidebar"]{background:var(--dark)}[data-testid="stSidebar"] *{color:var(--cream)}
[data-testid="stSidebar"] .stButton button[kind]{background:transparent!important;border:1px solid rgba(247,248,242,.6)!important;color:var(--cream)!important}
[data-testid="stSidebar"] .stButton button[kind]:hover{border-color:var(--clay)!important;background:rgba(204,88,51,.18)!important}
/* tabs as the demo's sticky step pills (Streamlit 1.68 renders react-aria tabs) */
.stTabs [role="tablist"]{gap:8px;position:sticky;top:0;z-index:50;background:rgba(247,248,242,.94);backdrop-filter:blur(12px);padding:10px 0;flex-wrap:wrap}
.stTabs [role="tablist"]::after,.stTabs [data-testid="stTab"]::after,.stTabs [data-testid="stTab"]::before{display:none!important}
.stTabs [data-testid="stTab"]{border-radius:99px;padding:0 18px;min-height:44px;display:flex;align-items:center;border:1px solid rgba(51,59,48,.2);background:#fff;color:var(--dark);box-shadow:none!important;transition:background .2s,color .2s,border-color .2s,transform .2s;cursor:pointer}
.stTabs [data-testid="stTab"] p{font:400 11px var(--mono)!important;letter-spacing:.12em;text-transform:uppercase;margin:0;color:inherit!important}
.stTabs [data-testid="stTab"]:hover{border-color:var(--dark);transform:translateY(-1px)}
.stTabs [data-testid="stTab"][aria-selected="true"]{background:var(--dark)!important;color:var(--cream)!important;border-color:var(--dark)!important}
.stTabs .react-aria-SelectionIndicator{display:none!important}
/* buttons: the demo's pill with a sliding fill */
.stButton>button,.stDownloadButton>button,.stFormSubmitButton>button{border-radius:99px;font:400 11px var(--mono);letter-spacing:.1em;text-transform:uppercase;min-height:48px;padding:0 24px;transition:transform .2s,background .3s,border-color .2s}
.stButton>button:hover,.stFormSubmitButton>button:hover{transform:translateY(-2px)}
.stButton>button[kind="primary"],.stFormSubmitButton>button[kind="primaryFormSubmit"]{background:var(--clay-deep);border:0;color:#fff}
.stButton>button[kind="primary"]:hover,.stFormSubmitButton>button[kind="primaryFormSubmit"]:hover{background:var(--dark);color:#fff}
.stButton>button[kind="secondary"],.stFormSubmitButton>button[kind="secondaryFormSubmit"]{background:#fff;border:1px solid rgba(51,59,48,.35);color:var(--dark)}
.stButton>button[kind="secondary"]:hover,.stFormSubmitButton>button[kind="secondaryFormSubmit"]:hover{background:var(--sage);border-color:var(--sage);color:var(--dark)}
.stButton>button p,.stFormSubmitButton>button p{font:inherit!important;letter-spacing:inherit}
.stButton>button:disabled,.stButton>button:disabled:hover{opacity:.45;transform:none;background:#fff!important;border-color:rgba(51,59,48,.35)!important;color:var(--dark)!important;cursor:not-allowed}
/* upload area: the demo's dashed drop zone */
[data-testid="stFileUploaderDropzone"]{border:2px dashed rgba(51,59,48,.3);border-radius:1.6rem;background:var(--cream);transition:border-color .2s,background .2s}
[data-testid="stFileUploaderDropzone"]:hover{border-color:var(--clay);background:#fff}
/* cards */
[data-testid="stMetric"]{background:#fff;border:1px solid var(--line);border-radius:1.8rem;padding:18px 22px}
[data-testid="stMetricValue"]{font-weight:800;letter-spacing:-.03em;color:var(--dark)}
[data-testid="stMetricLabel"] p{font:400 10px var(--mono)!important;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
[data-testid="stAlert"]{border-radius:1.2rem}
[data-testid="stToast"]{border-radius:1.2rem;background:var(--dark);color:var(--cream)}
/* headings */
.ss-head{display:flex;gap:18px;align-items:center;margin:4px 0 18px}.ss-head img{height:64px}
.ss-kick,.ss-lbl{font:400 11px var(--mono);letter-spacing:.18em;text-transform:uppercase;color:var(--clay-deep)}
.ss-lbl{display:flex;gap:12px;align-items:center;margin:18px 0 8px}.ss-lbl:before{content:"";width:24px;height:1px;background:currentColor}
.ss-head h1{margin:2px 0 0;font-size:clamp(28px,4.6vw,48px);font-weight:800;line-height:1.05}.ss-head p{margin:6px 0 0;color:#3d423a}
.ss-sec h2{font-weight:800;font-size:clamp(24px,3.4vw,36px);line-height:1.08;margin:0}
.ss-sec p{margin:8px 0 14px;max-width:46em;color:#3d423a;font-size:clamp(15px,1.5vw,17px)}
.ss-note{font-size:13px;color:var(--muted);border-left:3px solid var(--clay);padding-left:12px}
.ss-step{margin:0 0 18px}.ss-step p{margin:0;font:400 11px var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--muted)}
.ss-step ol{list-style:none;display:grid;grid-template-columns:repeat(3,1fr);gap:6px;padding:0;margin:8px 0 0;max-width:460px}
.ss-step li{height:4px;border-radius:99px;background:var(--soft);margin:0}.ss-step li.done{background:var(--olive)}.ss-step li.now{background:var(--clay)}
.ss-why{margin:4px 0 16px;padding:10px 14px;border-left:3px solid var(--olive);background:#fff;border-radius:6px;font-size:14px;color:var(--ink)}
[data-testid="stTextInputRootElement"],[data-testid="stNumberInputContainer"]{border-color:rgba(51,59,48,.65)!important}   /* 3:1 */
[data-testid="stHeaderActionElements"]{display:none}   /* 16 px heading-link icons: below the 24 px target size */
.ss-empty{margin:14px 0;padding:22px;border:1px dashed rgba(51,59,48,.3);border-radius:1.6rem;color:var(--muted);font-size:14.5px}
/* onboarding (brand_header(narrow=True)): brand bar top-left, then one left-aligned column of readable width.
   The app itself keeps the wide layout for its tables. */
.block-container:has(.ss-narrow),[data-testid="stMainBlockContainer"]:has(.ss-narrow){max-width:460px;margin:0 auto 0 clamp(20px,14vw,240px);padding-left:0;padding-right:20px}
.ss-bar{display:flex;align-items:center;gap:14px;margin:0 0 36px}
.ss-bar img{height:clamp(36px,3.4vw,48px)}
.ss-bar .ss-kick{font-size:10.5px}
@media (min-width:900px){.ss-bar{position:fixed;top:22px;left:clamp(20px,2.6vw,44px);margin:0;z-index:999990}}
.stApp:has([data-testid="stSidebar"][data-collapsed="false"]) .ss-bar{position:static;margin:0 0 36px}   /* never under an open sidebar */
.block-container:has(.ss-narrow) .ss-head{display:block;margin:0 0 26px}
.block-container:has(.ss-narrow) .ss-head h1{font-size:clamp(28px,3.4vw,40px);line-height:1.1;letter-spacing:-.01em}
.block-container:has(.ss-narrow) .ss-head p{margin-top:12px;font-size:16px;line-height:1.55;color:var(--muted)}
.block-container:has(.ss-narrow) [data-testid="stForm"]{padding:20px 18px}
.block-container:has(.ss-narrow) [data-testid="stFormSubmitButton"],.block-container:has(.ss-narrow) [data-testid="stFormSubmitButton"] button,
.block-container:has(.ss-narrow) [data-testid="stLinkButton"],.block-container:has(.ss-narrow) [data-testid="stLinkButton"] a{width:100%}
.block-container:has(.ss-narrow) [data-testid="stElementContainer"]:has([data-testid="stFormSubmitButton"],[data-testid="stLinkButton"]),
.block-container:has(.ss-narrow) [data-testid="stElementContainer"]:has([data-testid="stFormSubmitButton"],[data-testid="stLinkButton"])>div{width:100%!important}
@media (max-width:640px){.block-container:has(.ss-narrow),[data-testid="stMainBlockContainer"]:has(.ss-narrow){margin:0;padding:3.5rem 20px 2rem;max-width:none}}
@media (max-width:640px){.ss-head{flex-direction:column;align-items:flex-start;gap:8px}.ss-head img{height:40px}.ss-head p{font-size:15px}
.stTabs [role="tablist"]{gap:6px;flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none}.stTabs [data-testid="stTab"]{padding:0 12px;flex:0 0 auto}}
@media (prefers-reduced-motion: reduce){*{transition:none!important;animation:none!important}}
</style>"""

def apply_theme(): st.markdown(CSS, unsafe_allow_html=True)
def sidebar_logo(): st.sidebar.markdown(f'<img src="{_svg("logo-stacked-light.svg")}" alt="The Second Story" style="height:96px;margin:6px 0 14px">', unsafe_allow_html=True)

def brand_header(title_html, sub, narrow=False):
    """title_html is trusted, static markup (it may contain <em class="ss">). narrow: a step before the app itself
    (sign in, the lock, recovery codes): the page becomes one calm, centred column, one task at a time."""
    if narrow:
        st.markdown(f'<span class="ss-narrow" hidden></span><div class="ss-bar"><img src="{_svg("logo-stacked.svg")}" '
                    f'alt="The Second Story"><span class="ss-kick">Second Story Finance · prototype</span></div>'
                    f'<div class="ss-head"><div><h1>{title_html}</h1><p>{sub}</p></div></div>', unsafe_allow_html=True)
        return
    st.markdown(f'<div class="ss-head"><img src="{_svg("logo-stacked.svg")}" alt="The Second Story"><div><span class="ss-kick">Second Story Finance · prototype</span>'
                f'<h1>{title_html}</h1><p>{sub}</p></div></div>', unsafe_allow_html=True)

STEPS = ("Account", "Second lock", "First statement")
WHY_LOCK = ("Why we ask: a statement shows who pays you, where you shop and what you earn. A second lock keeps that "
            "yours, even if someone learns your password.")
WHY_UPLOAD = "Up to 10 MB. The PDF itself is never stored: its lines are read on our server and kept only if you save them."

def stepper(n):
    """The honest first-visit counter: step n of the 3 (account, second lock, first statement). Same look as /app."""
    bars = "".join(f'<li class="{"done" if i < n - 1 else "now" if i == n - 1 else ""}"></li>' for i in range(3))
    st.markdown(f'<div class="ss-step"><p>Step {n} of 3 · {STEPS[n - 1]}</p><ol aria-hidden="true">{bars}</ol></div>',
                unsafe_allow_html=True)

def why(text):
    st.markdown(f'<p class="ss-why">{text}</p>', unsafe_allow_html=True)

def section(kicker, title_html, lead=""):
    """The demo's step heading: kicker line, headline with an italic accent, short lead. Static, trusted text only."""
    st.markdown(f'<div class="ss-sec"><div class="ss-lbl">{kicker}</div><h2>{title_html}</h2>{f"<p>{lead}</p>" if lead else ""}</div>', unsafe_allow_html=True)

def empty(text):
    st.markdown(f'<div class="ss-empty">{text}</div>', unsafe_allow_html=True)
