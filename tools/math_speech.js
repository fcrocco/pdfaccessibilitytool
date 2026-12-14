// LaTeX -> MathML (MathJax) and spoken text (Speech Rule Engine, ClearSpeak), for the math reading step.
// Reads a JSON array of LaTeX strings on stdin; writes a JSON array of {mathml, speech} or {error} on stdout.
// Works offline: MathJax and the speech rules come from node_modules.
const {mathjax} = require('mathjax-full/js/mathjax.js');
const {TeX} = require('mathjax-full/js/input/tex.js');
const {AllPackages} = require('mathjax-full/js/input/tex/AllPackages.js');
const {SerializedMmlVisitor} = require('mathjax-full/js/core/MmlTree/SerializedMmlVisitor.js');
const {liteAdaptor} = require('mathjax-full/js/adaptors/liteAdaptor.js');
const {RegisterHTMLHandler} = require('mathjax-full/js/handlers/html.js');
const {STATE} = require('mathjax-full/js/core/MathItem.js');
const sre = require('speech-rule-engine');

const adaptor = liteAdaptor();
RegisterHTMLHandler(adaptor);
// no links, classes, or styles from LaTeX (the 'html' package)
const doc = mathjax.document('', {InputJax: new TeX({packages: AllPackages.filter(p => !['bussproofs', 'html'].includes(p))})});
const visitor = new SerializedMmlVisitor();

function toMathML(latex, display) {
  const node = doc.convert(latex, {display, end: STATE.CONVERT});   // stop after the MathML stage
  return visitor.visitTree(node);
}

// What a listener should hear differs from what Speech Rule Engine guesses for some symbols in
// mathematics papers. These changes apply only to the copy sent to the speech engine.
function forSpeech(mml) {
  return mml
    // upright capital Greek (MathJax's default) is read as a unit or a shape: "ohms", "normal triangle"
    .replace(/<mi mathvariant="normal">((?:&#x3(?:9[1-9A-F]|A[0-9]);)|[\u0391-\u03A9])<\/mi>/g, '<mi mathvariant="italic">$1</mi>')
    // the engine says "triangle" for a capital Delta, which in a formula is a letter (a disc, a Laplacian)
    .replace(/<mi(?: mathvariant="italic")?>(?:&#x394;|\u0394)<\/mi>/g, '<mtext>Delta</mtext>')
    // the wedge product of differential forms, not logical "and"
    .replace(/<mo>(?:&#x2227;|\u2227)<\/mo>/g, '<mtext>wedge</mtext>');
}

// Named operators written as words (Diam, Vol, Rm): the engine reads "Diam times open paren X".
function operatorNames(latex) {
  const names = new Set();
  for (const m of latex.matchAll(/\\(?:operatorname|text|mathrm)\s*\{([A-Za-z]{2,})\}/g)) names.add(m[1]);
  return [...names];
}

function tidySpeech(speech, latex) {
  let s = speech
    .replace(/raised to the asterisk power|to the asterisk power|superscript asterisk/g, 'star')
    .replace(/\bpartial differential\b/g, 'partial')
    .replace(/\bhorizontal bar\b/g, 'bar')
    .replace(/\s+/g, ' ').trim();
  for (const name of operatorNames(latex)) {
    const re = new RegExp('\\b(' + name + '(?: sub(?: (?!times\\b|open\\b)[^ ]+){1,8})?) times (open paren)', 'g');
    s = s.replace(re, '$1 of $2');
  }
  return s;
}

async function main() {
  const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  await sre.setupEngine({locale: 'en', domain: 'clearspeak', modality: 'speech', style: 'default'});
  await sre.engineReady();
  const out = [];
  for (const item of input) {
    const latex = typeof item === 'string' ? item : item.latex;
    const display = typeof item === 'object' && !!item.display;
    try {
      const mathml = toMathML(latex, display);
      const speech = tidySpeech(sre.toSpeech(forSpeech(mathml)), latex);
      out.push({mathml, speech});
    } catch (e) {
      out.push({error: String(e && e.message || e)});
    }
  }
  process.stdout.write(JSON.stringify(out));
}
main().catch(e => { console.error(e); process.exit(1); });
