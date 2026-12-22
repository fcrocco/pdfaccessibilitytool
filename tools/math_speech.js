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

// ---- the copy of the MathML that is sent to the speech engine
// A raised part is not always a power. The engine reads C with a raised "2, alpha" as "the second comma alpha-th
// power of C" and a raised dagger as "raised to the dagger power". A raised part that is plainly a label is spoken in
// place as "superscript ...", the way a lowered part is spoken as "sub ...": it holds a comma, stands in parentheses,
// is a sign (dagger, star, sharp, perp, infinity), is a zero, an upright or Greek letter, or a run of letters (g with ij).
// Everything else (x squared, e to the negative x, y to the n minus 1) stays a power.
const WRAPPERS = new Set(['mrow', 'TeXAtom', 'inferredMrow', 'mstyle', 'mpadded']);
function leaves(node, out) {
  if (node.isToken) { out.push([node.kind, node.getText(), node.attributes.getExplicit('mathvariant')]); return true; }
  if (!WRAPPERS.has(node.kind)) return false;
  let flat = true;
  for (const c of node.childNodes) flat = leaves(c, out) && flat;
  return flat;
}
const PRIMES = /^[\u2032-\u2037'\u02B9]+$/;
const LABEL_SIGNS = /^[*\u2217\u22C6\u2020\u2021\u266D-\u266F\u22A5\u22A4\u221E\u2218\u00B0#\u2227\u2228\u2605\u2606]$/;
const LETTER = /^[A-Za-z\u0370-\u03FF\u{1D400}-\u{1D7FF}]$/u;
function isLabel(sup) {
  const t = [];
  const flat = leaves(sup, t);
  // a mark with an accent on it (a dagger with a hat) is still a mark
  const whole = unwrap(sup);
  if (!flat && whole && (whole.kind === 'mover' || whole.kind === 'munder')) {
    const base = unwrap(whole.childNodes[0]);
    if (base && base.isToken && LABEL_SIGNS.test(base.getText())) return true;
  }
  if (!t.length || t.every(([, x]) => PRIMES.test(x))) return false;          // primes are spoken well already
  if (t.some(([kind, x]) => kind === 'mo' && x === ',')) return flat;
  if (t.some(([, x]) => LABEL_SIGNS.test(x))) return flat;
  if (!flat) return false;
  if (t.length >= 3 && t[0][1] === '(' && t[t.length - 1][1] === ')' &&
      !t.slice(1, -1).some(([, x]) => x === '(' || x === ')')) return true;
  // alone: a zero, an upright letter, or a Greek letter (an index far more often than an exponent)
  if (t.length === 1 && t[0][0] === 'mn') return /^0+$/.test(t[0][1]);
  // a word in one piece (int, ext, max) names the thing; it is not an exponent
  if (t.length === 1 && t[0][0] === 'mi' && /^[A-Za-z]{2,}$/.test(t[0][1])) return true;
  if (t.length === 1 && t[0][0] === 'mi') return (t[0][2] === 'normal' && LETTER.test(t[0][1])) || /^[\u0370-\u03FF]$/.test(t[0][1]);
  if (t.length === 1) return false;
  return t.every(([kind, x]) => kind === 'mi' && LETTER.test(x));
}
// A power on a name that is followed by its argument is reordered by the engine: L^q(U) is "the q-th power of L of
// U", H^1(D) is "the first power of H of D". Those are spoken in place too. Squares, cubes, and inverses are not
// reordered ("f squared of x") and stay.
function unwrap(node) {
  while (node && WRAPPERS.has(node.kind) && node.childNodes.length === 1) node = node.childNodes[0];
  return node;
}
function firstLeaf(node) {
  while (node && !node.isToken) node = node.childNodes[0];
  return node;
}
function argumentFollows(node) {
  for (let up = 0; up < 4 && node.parent; up++) {
    const kids = node.parent.childNodes;
    let i = kids.indexOf(node) + 1;
    while (i < kids.length && kids[i].isToken && kids[i].getText() === '\u2061') i++;
    if (i < kids.length) {
      const leaf = firstLeaf(kids[i]);
      return !!leaf && leaf.kind === 'mo' && leaf.getText() === '(';
    }
    if (!WRAPPERS.has(node.parent.kind)) return false;
    node = node.parent;
  }
  return false;
}
function reordered(node, sup) {
  const t = [];
  if (!leaves(sup, t) || !t.length || t.length > 3 || t.every(([, x]) => PRIMES.test(x))) return false;
  const text = t.map(([, x]) => x).join('');
  if (/^(?:[23]|[-\u2212]1)$/.test(text)) return false;
  return argumentFollows(node);
}
function spokenInPlace(node, base, sup) {
  const b = unwrap(base);
  if (b && b.isToken && b.kind === 'mo') return false;        // limits of an integral or a sum
  return isLabel(sup) || reordered(node, sup);
}
const MARK = '<mo>&#x220E;</mo>';     // spoken "end of proof"; tidySpeech turns "sub end of proof" into "superscript"
const UNDERBARS = /^[\u2015_\u0332\u00AF\u203E\u2013\u2014]$/;

class SpeechVisitor extends SerializedMmlVisitor {
  label(sup) {
    // parentheses around the whole label are words here, or the engine drops them
    return this.visitNode(sup, '')
      .replace(/^((?:\s*<mrow[^>]*>)*\s*)<mo[^>]*>\(<\/mo>/, '$1<mtext>open paren</mtext>')
      .replace(/<mo[^>]*>\)<\/mo>((?:\s*<\/mrow>)*\s*)$/, '<mtext>close paren</mtext>$1');
  }
  visitMsupNode(node, space) {
    const [base, sup] = node.childNodes;
    if (!spokenInPlace(node, base, sup)) return this.visitDefault(node, space);
    return '<msub>' + this.visitNode(base, '') + '<mrow>' + MARK + this.label(sup) + '</mrow></msub>';
  }
  visitMsubsupNode(node, space) {
    const [base, sub, sup] = node.childNodes;
    if (!spokenInPlace(node, base, sup)) return this.visitDefault(node, space);
    return '<msub><msub>' + this.visitNode(base, '') + this.visitNode(sub, '') + '</msub><mrow>' + MARK + this.label(sup) + '</mrow></msub>';
  }
  visitMunderNode(node, space) {
    // a line under a letter: the engine says "over bar"
    const [base, under] = node.childNodes;
    const t = [];
    if (leaves(under, t) && t.length === 1 && UNDERBARS.test(t[0][1])) return '<mrow>' + this.visitNode(base, '') + '<mtext>underbar</mtext></mrow>';
    return this.visitDefault(node, space);
  }
}
const speechVisitor = new SpeechVisitor();

function toMathML(latex, display) {
  const node = doc.convert(latex, {display, end: STATE.CONVERT});   // stop after the MathML stage
  return {mathml: visitor.visitTree(node), spoken: speechVisitor.visitTree(node)};
}

// What a listener should hear differs from what Speech Rule Engine guesses for some symbols in
// mathematics papers. These changes apply only to the copy sent to the speech engine.
const BAR = '<mo[^>]*>(?:\\||&#x2223;|\u2223)</mo>', LANGLE = '<mo[^>]*>(?:&#x27E8;|\u27E8|&#x2329;|\u2329)</mo>',
  RANGLE = '<mo[^>]*>(?:&#x27E9;|\u27E9|&#x232A;|\u232A)</mo>';
const INSIDE = '((?:(?!' + BAR + '|' + LANGLE + '|' + RANGLE + ')[\\s\\S]){1,600}?)';
const BRAKET = new RegExp(LANGLE + INSIDE + BAR + INSIDE + RANGLE, 'g'), KET = new RegExp(BAR + INSIDE + RANGLE, 'g'),
  BRA = new RegExp(LANGLE + INSIDE + BAR, 'g');

function forSpeech(mml) {
  return mml
    // upright capital Greek (MathJax's default) is read as a unit or a shape: "ohms", "normal triangle"
    .replace(/<mi mathvariant="normal">((?:&#x3(?:9[1-9A-F]|A[0-9]);)|[\u0391-\u03A9])<\/mi>/g, '<mi mathvariant="italic">$1</mi>')
    // the engine says "triangle" for a capital Delta, which in a formula is a letter (a disc, a Laplacian)
    .replace(/<mi(?: mathvariant="italic")?>(?:&#x394;|\u0394)<\/mi>/g, '<mtext>Delta</mtext>')
    // the wedge product of differential forms, not logical "and"
    .replace(/<mo>(?:&#x2227;|\u2227)<\/mo>/g, '<mtext>wedge</mtext>')
    // a name the reader gave letter by letter (d v o l) is one word
    .replace(/(?:<mi mathvariant="normal">[A-Za-z]<\/mi>\s*){3,}/g,
             m => '<mi mathvariant="normal">' + m.replace(/<[^>]+>|\s+/g, '') + '</mi>')
    // "normal infinity", "normal d", "bold italic x": the style word adds nothing a listener needs
    .replace(/<mi mathvariant="normal">((?:&#x[0-9A-F]+;)|[^<&])<\/mi>/g, '<mi>$1</mi>')
    .replace(/mathvariant="bold-italic"/g, 'mathvariant="bold"')
    // an arrow over a letter or a pair of points is a vector: "vector J", not "J right arrow"
    .replace(/<mover>((?:(?!<mover|<\/mover>)[\s\S])*?)<mo[^>]*>(?:&#x2192;|\u2192|&#x20D7;|\u20D7)<\/mo>\s*<\/mover>/g,
             '<mrow><mtext>vector</mtext>$1</mrow>')
    // quantum states: <a|b>, |a>, <a|. The engine pairs the bars as an absolute value or says "divides".
    .replace(BRAKET, (m, a, b) => '<mtext>bra</mtext>' + a + '<mtext>ket</mtext>' + b)
    .replace(KET, (m, a) => '<mtext>ket</mtext>' + a)
    .replace(BRA, (m, a) => '<mtext>bra</mtext>' + a);
}

// An equation of one row inside an alignment (the picture reader writes these) is announced as "1 lines Line 1:".
function oneRow(latex) {
  const m = /^\s*\\begin\{(aligned|split|align\*?|gathered)\}([\s\S]*)\\end\{\1\}\s*$/.exec(latex);
  if (!m || /\\\\|\\begin\{|\\cr\b/.test(m[2])) return null;
  return m[2].replace(/(^|[^\\])&/g, '$1 ');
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
    // a raised label (see isLabel)
    .replace(/\bsub end of proof\b/g, 'superscript')
    .replace(/\bsuperscript asterisk\b/g, 'star')
    // signs the engine has no word for, or names by their shape
    .replace(/\s*\u266F\s*/g, ' sharp ').replace(/\s*\u266E\s*/g, ' natural ').replace(/\s*\u266D\s*/g, ' flat ')
    .replace(/\bright arrow from bar\b/g, 'maps to')
    .replace(/\bcircled times\b/g, 'tensor').replace(/\bcircled plus\b/g, 'direct sum')
    .replace(/\bup tack\b/g, 'perp').replace(/\bwhite medium square\b/g, 'box')
    // norm bars, Fraktur letters, the Greek letter's spelling
    .replace(/\bthe metric of\b/g, 'the norm of')
    .replace(/\bGerman\b/g, 'fraktur')
    .replace(/\blamda\b/g, 'lambda').replace(/\bLamda\b/g, 'Lambda')
    // marks over a sign or a letter: "partial sign with bar over it", "z dot above"
    .replace(/\b(\w+) sign with (bar|hat|tilde|dot|check) over it\b/g, '$1 $2')
    .replace(/\barrow sign with\b/g, 'arrow with')
    .replace(/\b(dot|ring) above\b/g, '$1')
    // an upright bar is not always "divides" (a set, a restriction, a condition, a quantum state): name the sign
    .replace(/\bdivides\b/g, 'vertical bar')
    // complex projective space, the nonzero complex numbers
    .replace(/\bthe complex numbers double struck cap P\b/g, 'C P').replace(/\bdouble struck cap P\b/g, 'P')
    .replace(/\bC P squared\b/g, 'C P 2').replace(/\bC P cubed\b/g, 'C P 3')
    .replace(/\bc-asterisk\b/g, 'C star')
    // an empty cell before the equals sign of a continued line
    .replace(/\b(Line \d+: )blank /g, '$1')
    .replace(/\s+/g, ' ').trim();
  // a subscripted letter followed by one letter in brackets, T_{it}(m): a quantity that depends on m, read
  // "T sub i t of m"; the engine drops the brackets around a single letter and reads "times m"
  for (const m of latex.matchAll(/_\{(?:[^{}]|\{[^{}]*\})*\}\(([A-Za-z])\)/g)) {
    const re = new RegExp('(\\bsub(?: (?!times\\b|of\\b)[^ ]+){1,6}) times ' + m[1] + '\\b', 'g');
    s = s.replace(re, '$1 of ' + m[1]);
  }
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
      const {mathml, spoken} = toMathML(latex, display);
      let forEngine = spoken;
      const row = oneRow(latex);
      if (row !== null) {
        try { forEngine = toMathML(row, display).spoken; } catch (e) { forEngine = spoken; }
      }
      const speech = tidySpeech(sre.toSpeech(forSpeech(forEngine)), latex);
      out.push({mathml, speech});
    } catch (e) {
      out.push({error: String(e && e.message || e)});
    }
  }
  process.stdout.write(JSON.stringify(out));
}
main().catch(e => { console.error(e); process.exit(1); });
