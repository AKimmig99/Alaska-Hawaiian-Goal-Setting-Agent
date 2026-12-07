// Design-token guard (Auro, compliance level AA).
// Every file under src/ (.css .scss .ts .tsx, recursively, nothing exempt) must take colour, spacing, radius and
// type values from Auro tokens (--ds-*, --wcss-*). This test fails with file:line:rule on any literal.
// The scanner is table-driven (RULES) and exported (scanSource, scanDir) so the negative controls can call it.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { describe, it } from 'node:test'

export interface Violation {
  rule: string
  line: number
  snippet: string
}
export interface FileViolation extends Violation {
  file: string
}
interface Rule {
  name: string
  description: string
  exts: readonly string[]
  /** Returns offsets (into the comment-stripped source) of every violation. */
  find: (src: string, ext: string) => number[]
}

// ---------------------------------------------------------------------------------------------
// Preparation: strip comments and url()/import contents, keeping offsets and line numbers intact.
// ---------------------------------------------------------------------------------------------
const blank = (s: string): string => s.replace(/[^\n]/g, ' ')
const isStyleExt = (ext: string): boolean => ext === '.css' || ext === '.scss'

function stripCssComments(t: string, scss: boolean): string {
  const out = t.split('')
  const n = t.length
  const blankRange = (a: number, b: number): void => {
    for (let k = a; k < b; k++) if (out[k] !== '\n') out[k] = ' '
  }
  let i = 0
  while (i < n) {
    const c = t[i]
    if (c === '"' || c === "'") {
      let j = i + 1
      while (j < n && t[j] !== c && t[j] !== '\n') {
        if (t[j] === '\\') j++
        j++
      }
      i = j + 1
    } else if (c === '/' && t[i + 1] === '*') {
      const j = t.indexOf('*/', i + 2)
      const end = j < 0 ? n : j + 2
      blankRange(i, end)
      i = end
    } else if (scss && c === '/' && t[i + 1] === '/') {
      let j = i
      while (j < n && t[j] !== '\n') j++
      blankRange(i, j)
      i = j
    } else if ((c === 'u' || c === 'U') && /^url\(/i.test(t.slice(i, i + 4)) && !/[\w-]/.test(t[i - 1] ?? '')) {
      const j = t.indexOf(')', i)
      i = j < 0 ? n : j + 1
    } else {
      i++
    }
  }
  return out.join('')
}

const REGEX_PREV = new Set('(,=:[!&|?{};+-*%^~'.split(''))
const REGEX_WORDS = /(?:^|[^\w$])(return|typeof|case|in|of|void|delete|throw|yield|await)$/

function stripTsComments(t: string): string {
  const out = t.split('')
  const n = t.length
  const blankRange = (a: number, b: number): void => {
    for (let k = a; k < b; k++) if (out[k] !== '\n') out[k] = ' '
  }
  const regexAllowed = (i: number): boolean => {
    let k = i - 1
    while (k >= 0 && /\s/.test(out[k])) k--
    if (k < 0) return true
    if (REGEX_PREV.has(out[k])) return true
    return /\w/.test(out[k]) && REGEX_WORDS.test(out.slice(Math.max(0, k - 10), k + 1).join(''))
  }
  const stack: string[] = []
  let inTemplate = false
  let i = 0
  while (i < n) {
    const c = t[i]
    if (inTemplate) {
      if (c === '\\') i += 2
      else if (c === '`') {
        inTemplate = false
        i++
      } else if (c === '$' && t[i + 1] === '{') {
        stack.push('tpl')
        inTemplate = false
        i += 2
      } else i++
      continue
    }
    if (c === "'" || c === '"') {
      // A quote that never closes on its line is JSX text (an apostrophe): stop at the newline.
      let j = i + 1
      while (j < n && t[j] !== c && t[j] !== '\n') {
        if (t[j] === '\\') j++
        j++
      }
      i = j + 1
    } else if (c === '`') {
      inTemplate = true
      i++
    } else if (c === '{') {
      stack.push('{')
      i++
    } else if (c === '}') {
      if (stack.pop() === 'tpl') inTemplate = true
      i++
    } else if (c === '/' && t[i + 1] === '/') {
      let j = i
      while (j < n && t[j] !== '\n') j++
      blankRange(i, j)
      i = j
    } else if (c === '/' && t[i + 1] === '*') {
      const j = t.indexOf('*/', i + 2)
      const end = j < 0 ? n : j + 2
      blankRange(i, end)
      i = end
    } else if (c === '/' && regexAllowed(i)) {
      // Regex literal: blank its body (patterns are not colour usage).
      let j = i + 1
      let inClass = false
      while (j < n && t[j] !== '\n') {
        const ch = t[j]
        if (ch === '\\') {
          j += 2
          continue
        }
        if (ch === '[') inClass = true
        else if (ch === ']') inClass = false
        else if (ch === '/' && !inClass) break
        j++
      }
      if (t[j] === '/') {
        blankRange(i + 1, j)
        i = j + 1
      } else i++
    } else {
      i++
    }
  }
  return out.join('')
}

function prepare(text: string, ext: string): string {
  let s = isStyleExt(ext) ? stripCssComments(text, ext === '.scss') : stripTsComments(text)
  s = s.replace(/(?<![\w-])url\(\s*(?:"[^"\n]*"|'[^'\n]*'|[^)]*)\)/gi, blank)
  if (isStyleExt(ext)) {
    s = s.replace(/@(?:import|use|forward)\b[^;]*;/g, (m) => m.replace(/(['"])[^'"\n]*\1/g, blank))
  } else {
    s = s.replace(/(\bfrom\s*|\bimport\s*\(?\s*)(['"])[^'"\n]*\2/g, (m, pre: string) => pre + blank(m.slice(pre.length)))
  }
  return s
}

// ---------------------------------------------------------------------------------------------
// Shared vocabulary
// ---------------------------------------------------------------------------------------------
const NAMED_COLOURS = new Set(
  (
    'aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood cadetblue ' +
    'chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey ' +
    'darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen darkslateblue darkslategray ' +
    'darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen ' +
    'fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender ' +
    'lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey ' +
    'lightpink lightsalmon lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen ' +
    'linen magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen ' +
    'mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite navy oldlace olive olivedrab orange ' +
    'orangered orchid palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue purple ' +
    'rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna silver skyblue slateblue ' +
    'slategray slategrey snow springgreen steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke yellow ' +
    'yellowgreen'
  ).split(' '),
)
const ALLOWED_PAINT = new Set(['transparent', 'currentcolor', 'inherit', 'none', 'unset', 'initial', 'revert'])
const FAMILY_KEYWORDS = new Set(['inherit', 'initial', 'unset', 'revert', 'revert-layer'])

const HEX = /(?<![\w&#/.-])#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![\w-])/gi
const HASH_CONTEXT = /(href|id|htmlFor|to|aria-[a-z]+|querySelector(All)?\(|getElementById\(|hash\s*[=:]+|location\.hash\s*===?)\s*=?\s*\(?\{?\s*$/i
const COLOUR_FN = /(?<![\w.-])(?:rgba?|hsla?|hwb|oklch|oklab|lab|lch)\s*\(/gi
const COLOUR_FN_CSS = /(?<![\w.-])color\s*\(/gi
const COLOUR_FN_TS = /(?<![\w.-])color\s*\(\s*(?:from|srgb|display-p3|a98-rgb|prophoto-rgb|rec2020|xyz)/gi
const COLOUR_PROP =
  /^(?:--[\w-]+|color|background(?:-color|-image)?|border(?:-(?:top|right|bottom|left|block|inline)(?:-(?:start|end))?)?(?:-color)?|outline(?:-color)?|fill|stroke|stop-color|flood-color|lighting-color|box-shadow|text-shadow|caret-color|accent-color|text-decoration(?:-color)?|text-emphasis-color|column-rule(?:-color)?|scrollbar-color)$/i
const TS_COLOUR_KEYS = 'fill|stroke|color|background|backgroundColor|borderColor|stopColor|floodColor|outline|outlineColor|border|boxShadow|textShadow|caretColor|accentColor'

const stripVar = (v: string): string => {
  let prev: string
  let s = v
  do {
    prev = s
    s = s.replace(/var\(\s*--[\w-]+\s*\)/g, 'VAR')
  } while (s !== prev)
  return s
}
const hasNamedColour = (value: string): boolean => {
  for (const m of value.matchAll(/(?<![\w$#-])[a-z]+(?:-[a-z]+)*(?![\w(-])/gi)) {
    if (NAMED_COLOURS.has(m[0].toLowerCase())) return true
  }
  return false
}
const isLiteralColour = (raw: string): boolean => {
  const v = raw.trim().toLowerCase()
  if (!v || ALLOWED_PAINT.has(v) || v.startsWith('var(') || v.startsWith('url(')) return false
  return /^#[0-9a-f]{3,8}$/.test(v) || /^(?:rgba?|hsla?|hwb|oklch|oklab|lab|lch|color)\(/.test(v) || NAMED_COLOURS.has(v)
}
const indices = (re: RegExp, src: string): number[] => Array.from(src.matchAll(re), (m) => m.index)

// ---------------------------------------------------------------------------------------------
// Rule matchers
// ---------------------------------------------------------------------------------------------
function findHex(src: string, ext: string): number[] {
  const out: number[] = []
  for (const m of src.matchAll(HEX)) {
    const i = m.index
    const end = i + m[0].length
    if (isStyleExt(ext)) {
      // Selectors (#abc { ... }) are not colours: a declaration ends with ; or }, a selector with {.
      const next = /[;{}]/.exec(src.slice(end))
      if (next?.[0] === '{') continue
      out.push(i)
      continue
    }
    const before = src.slice(0, i)
    const q = before.slice(-1)
    if (/['"`]/.test(q) && src[end] === q) {
      if (!HASH_CONTEXT.test(before.slice(-40, -1))) out.push(i) // whole string is a hex colour
    } else if (/[:(,]\s*$|(?:\d[a-z%]*|solid|dashed|dotted|double|inset)\s+$/i.test(before)) {
      out.push(i) // CSS-ish context inside a string: `color: #fff`
    }
  }
  return out
}

function findColourFunctions(src: string, ext: string): number[] {
  const out = indices(COLOUR_FN, src)
  out.push(...indices(isStyleExt(ext) ? COLOUR_FN_CSS : COLOUR_FN_TS, src))
  return out
}

function findNamedColours(src: string, ext: string): number[] {
  const out: number[] = []
  if (isStyleExt(ext)) {
    for (const m of src.matchAll(/(?<![\w-])(--[\w-]+|[a-z-]+)\s*:\s*([^;{}]+)(?=[;}])/gi)) {
      if (COLOUR_PROP.test(m[1]) && hasNamedColour(m[2])) out.push(m.index)
    }
    return out
  }
  const key = new RegExp(`\\b(?:${TS_COLOUR_KEYS})\\b['"]?\\s*[:=]\\s*\\{?\\s*(['"\`])\\s*([a-z]+)\\s*\\1`, 'gi')
  for (const m of src.matchAll(key)) if (NAMED_COLOURS.has(m[2].toLowerCase())) out.push(m.index)
  const inString = /\b(?:color|background(?:-color)?|border-color|fill|stroke|outline-color)\s*:\s*([a-z]+)\s*(?=[;'"`])/gi
  for (const m of src.matchAll(inString)) if (NAMED_COLOURS.has(m[1].toLowerCase())) out.push(m.index)
  return out
}

function findPx(src: string): number[] {
  return indices(/\d(?:\.\d+)?px\b/gi, src)
}

// Motion durations: a literal time in a CSS animation/transition property. 0 and the reduced-motion idiom (0.01ms) pass.
function findDuration(src: string): number[] {
  const out: number[] = []
  for (const m of src.matchAll(/(?:animation|transition)(?:-duration|-delay)?\s*:[^;{}]*/gi)) {
    for (const t of m[0].matchAll(/(?<![\w.-])(\d*\.?\d+)(m?s)\b/gi)) {
      if (Number(t[1]) === 0 || (t[1] === '0.01' && t[2].toLowerCase() === 'ms')) continue
      out.push((m.index ?? 0) + (t.index ?? 0))
    }
  }
  return out
}

// Colours assembled at runtime: '#' + hex, `#${...}`, 'rgb(' + ..., and utility-class arbitrary values like text-[#fff].
function findRuntimeColour(src: string): number[] {
  return [
    ...indices(/['"`]#['"`]\s*\+|['"`]#\$\{|`#\$\{|['"`](?:rgba?|hsla?)\(['"`]\s*\+/g, src),
    ...indices(/-\[(?:#[0-9a-f]{3,8}|(?:rgba?|hsla?)\([^\]]*)\]/gi, src),
  ]
}

const SIZE_UNIT = /\d(?:\.\d+)?(?:px|rem|em|pt|%|vw|vh|vmin|vmax|ch|ex|cm|mm|in|pc)/i
function badFontSizeValue(raw: string): boolean {
  const v = raw.replace(/!important/gi, '').trim()
  if (/^(?:inherit|initial|unset|revert)$/i.test(v)) return false
  const w = stripVar(v)
  if (!/\d/.test(w)) return false
  // calc()/clamp() built from tokens with only unitless multipliers is fine.
  if (/^(?:calc|clamp|min|max)\(/i.test(w) && w.includes('VAR') && !SIZE_UNIT.test(w)) return false
  return true
}

function findFontSize(src: string, ext: string): number[] {
  const out: number[] = []
  const decl = isStyleExt(ext) ? /(?<![\w-])font-size\s*:\s*([^;{}'"`]+)/gi : /(?<![\w-])font-size\s*:\s*([^;{}'"`\n]+)/gi
  for (const m of src.matchAll(decl)) if (badFontSizeValue(m[1])) out.push(m.index)
  if (isStyleExt(ext)) {
    for (const m of src.matchAll(/(?<![\w-])font\s*:\s*([^;{}]+)/gi)) {
      const v = stripVar(m[1].replace(/!important/gi, '')).trim()
      if (/\d(?:\.\d+)?(?:px|rem|em|pt|%|vw|vh|ch|ex)\b|\b\d+(?:\.\d+)?\s*\//i.test(v)) out.push(m.index)
    }
    return out
  }
  for (const m of src.matchAll(/\bfontSize\s*:\s*([^,}\n]+)/g)) {
    const v = m[1].trim()
    const str = /^(['"`])(.*?)\1/.exec(v)
    if (str ? badFontSizeValue(str[2]) : /^-?\.?\d/.test(v)) out.push(m.index)
  }
  return out
}

function badFamilyList(raw: string): boolean {
  const v = stripVar(raw.replace(/!important/gi, '')).trim()
  const items = v.split(',').map((s) => s.trim()).filter(Boolean)
  return items.some((i) => !(FAMILY_KEYWORDS.has(i.toLowerCase()) || i === 'VAR' || i.startsWith('$') || i.startsWith('#{')))
}
const FONT_SHORTHAND_OK =
  /^(?:VAR|normal|italic|oblique|bold|bolder|lighter|small-caps|inherit|initial|unset|revert|\d*\.?\d+(?:px|rem|em|pt|%|vw|vh|ch|ex)?|(?:xx?x?-)?(?:small|large)|medium|smaller|larger|caption|icon|menu|message-box|small-caption|status-bar|\$.*|#\{.*)$/i

function findFontFamily(src: string, ext: string): number[] {
  const out: number[] = []
  const fam = isStyleExt(ext)
    ? /(?<![\w-])font-family\s*:\s*([^;{}]+)/gi
    : /(?<![\w-])font-family\s*:\s*((?:"[^"\n]*"|'[^'\n]*'|[^;{}'"`\n])+)/gi
  for (const m of src.matchAll(fam)) if (badFamilyList(m[1])) out.push(m.index)
  if (isStyleExt(ext)) {
    for (const m of src.matchAll(/(?<![\w-])font\s*:\s*([^;{}]+)/gi)) {
      const v = stripVar(m[1].replace(/!important/gi, '')).trim()
      if (/["']/.test(v) || v.split(/[\s,/]+/).filter(Boolean).some((t) => !FONT_SHORTHAND_OK.test(t))) out.push(m.index)
    }
    return out
  }
  for (const m of src.matchAll(/\bfontFamily\s*:\s*(?:"([^"\n]*)"|'([^'\n]*)'|`([^`]*)`)/g)) {
    if (badFamilyList(m[1] ?? m[2] ?? m[3] ?? '')) out.push(m.index)
  }
  return out
}

function findInlineStyle(src: string): number[] {
  const out: number[] = []
  for (const m of src.matchAll(/\bstyle\s*=\s*\{\{([\s\S]*?)\}\}/g)) {
    const bodyStart = m.index + m[0].indexOf('{{') + 2
    for (const e of m[1].matchAll(/(['"]?[\w$-]+['"]?)\s*:\s*((?:[^,()]|\([^)]*\))+)/g)) {
      const v = stripVar(e[2]).trim()
      const bareName = /^(['"`])\s*([a-z]+)\s*\1$/i.exec(v)
      const literalNumber = /(?:^|[^\w$.])-?\.?\d/.test(v)
      const literalColour =
        new RegExp(HEX.source, 'i').test(v) ||
        new RegExp(COLOUR_FN.source, 'i').test(v) ||
        (bareName !== null && NAMED_COLOURS.has(bareName[2].toLowerCase()))
      if (literalNumber || literalColour) out.push(bodyStart + e.index)
    }
  }
  return out
}

function findSvgPaint(src: string): number[] {
  const out: number[] = []
  const attr = /(?<![\w-])(?:fill|stroke|stop-color|stopColor|flood-color|floodColor)=(?:"([^"]*)"|'([^']*)'|\{\s*(?:"([^"]*)"|'([^']*)'|`([^`]*)`)\s*\})/g
  for (const m of src.matchAll(attr)) {
    const v = m[1] ?? m[2] ?? m[3] ?? m[4] ?? m[5] ?? ''
    if (isLiteralColour(v)) out.push(m.index)
  }
  return out
}

// width/height on <img>/<video>/<canvas>/<iframe>/<input> are intrinsic dimensions, not styling: skipped.
const INTRINSIC_TAGS = /^<(?:img|video|canvas|iframe|input|source)\b/i
function findIconSize(src: string): number[] {
  const out: number[] = []
  for (const m of src.matchAll(/(?<![\w-])(size|iconSize|width|height|font-size|fontSize)=(?:\{\s*)?['"`]?\s*-?\.?\d/g)) {
    if ((m[1] === 'width' || m[1] === 'height') && INTRINSIC_TAGS.test(src.slice(src.lastIndexOf('<', m.index), m.index))) continue
    out.push(m.index)
  }
  return out
}

const ALL = ['.css', '.scss', '.ts', '.tsx'] as const
export const RULES: readonly Rule[] = [
  { name: 'color-hex', description: 'hex colour literal (#rgb, #rgba, #rrggbb, #rrggbbaa)', exts: ALL, find: findHex },
  { name: 'color-function', description: 'rgb()/rgba()/hsl()/hsla()/hwb()/oklch()/color() colour function', exts: ALL, find: findColourFunctions },
  { name: 'color-named', description: 'CSS named colour used as a colour value', exts: ALL, find: findNamedColours },
  { name: 'px', description: 'px value (incl. 0px and @media queries)', exts: ALL, find: (src) => findPx(src) },
  { name: 'duration', description: 'literal animation/transition time (use Auro motion tokens)', exts: ['.css', '.scss'], find: (src) => findDuration(src) },
  { name: 'runtime-colour', description: "colour built at runtime ('#' + hex, `#${x}`) or an arbitrary-value utility class (text-[#fff])", exts: ['.ts', '.tsx'], find: (src) => findRuntimeColour(src) },
  { name: 'font-size', description: 'literal font size (CSS, font shorthand, fontSize in JS/TSX)', exts: ALL, find: findFontSize },
  { name: 'font-family', description: 'literal font family name or generic keyword', exts: ALL, find: findFontFamily },
  { name: 'inline-style', description: 'style={{ ... }} with a literal number or colour', exts: ['.tsx'], find: (src) => findInlineStyle(src) },
  { name: 'svg-paint', description: 'fill=/stroke= attribute with a literal colour', exts: ['.ts', '.tsx'], find: (src) => findSvgPaint(src) },
  { name: 'icon-size', description: 'numeric size=/width=/height=/font-size= attribute', exts: ['.ts', '.tsx'], find: (src) => findIconSize(src) },
]

// ---------------------------------------------------------------------------------------------
// Scanners
// ---------------------------------------------------------------------------------------------
export function scanSource(text: string, ext: string): Violation[] {
  const src = prepare(text, ext)
  const newlines: number[] = []
  for (let i = src.indexOf('\n'); i >= 0; i = src.indexOf('\n', i + 1)) newlines.push(i)
  const lineOf = (idx: number): number => {
    let lo = 0
    let hi = newlines.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (newlines[mid] < idx) lo = mid + 1
      else hi = mid
    }
    return lo + 1
  }
  const lines = text.split('\n')
  const seen = new Set<string>()
  const out: Violation[] = []
  for (const rule of RULES) {
    if (!rule.exts.includes(ext)) continue
    for (const idx of rule.find(src, ext)) {
      const line = lineOf(idx)
      const key = `${rule.name}:${line}`
      if (seen.has(key)) continue
      seen.add(key)
      out.push({ rule: rule.name, line, snippet: (lines[line - 1] ?? '').trim().slice(0, 100) })
    }
  }
  return out.sort((a, b) => a.line - b.line || a.rule.localeCompare(b.rule))
}

export function scanDir(root: string): FileViolation[] {
  const out: FileViolation[] = []
  const walk = (dir: string): void => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) walk(full)
      else if ((ALL as readonly string[]).includes(path.extname(entry.name))) {
        for (const v of scanSource(fs.readFileSync(full, 'utf8'), path.extname(entry.name))) {
          out.push({ ...v, file: path.relative(root, full) })
        }
      }
    }
  }
  walk(root)
  return out
}

// ---------------------------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------------------------
const SRC = path.resolve(import.meta.dirname, '../src')

describe('design tokens guard (real tree)', () => {
  it('scans src/ with no violations', () => {
    const found = scanDir(SRC)
    if (found.length === 0) return
    const counts = new Map<string, number>()
    for (const v of found) counts.set(v.rule, (counts.get(v.rule) ?? 0) + 1)
    const summary = RULES.filter((r) => counts.has(r.name)).map((r) => `  ${r.name}: ${counts.get(r.name)}`)
    const listing = found.slice(0, 60).map((v) => `src/${v.file}:${v.line}:${v.rule}  ${v.snippet}`)
    const more = found.length > 60 ? [`... and ${found.length - 60} more`] : []
    assert.fail(`${found.length} design-token violations in src/\nper rule:\n${summary.join('\n')}\n${[...listing, ...more].join('\n')}`)
  })
})

describe('design tokens guard (negative controls: the scanner catches literals)', () => {
  const cases: { name: string; ext: string; src: string; rule: string }[] = [
    { name: 'hex colour in CSS', ext: '.css', src: '.a {\n  color: #fff;\n}', rule: 'color-hex' },
    { name: '8-digit hex in CSS', ext: '.css', src: '.a { background: #11223344; }', rule: 'color-hex' },
    { name: 'rgb() in CSS', ext: '.css', src: '.a { color: rgb(0, 0, 0); }', rule: 'color-function' },
    { name: 'rgba() in CSS', ext: '.css', src: '.a { color: rgba(0, 0, 0, 0.5); }', rule: 'color-function' },
    { name: 'hsl() in CSS', ext: '.css', src: '.a { color: hsl(10 20% 30%); }', rule: 'color-function' },
    { name: 'oklch() in CSS', ext: '.css', src: '.a { color: oklch(0.5 0.1 200); }', rule: 'color-function' },
    { name: 'named colour in CSS', ext: '.css', src: '.a { border: var(--ds-size-25) solid red; }', rule: 'color-named' },
    { name: 'named colour in a gradient', ext: '.css', src: '.a { background: linear-gradient(to right, white, var(--x)); }', rule: 'color-named' },
    { name: 'px in CSS', ext: '.css', src: '.a { margin: 8px; }', rule: 'px' },
    { name: '0px in CSS', ext: '.css', src: '.a { margin: 0px; }', rule: 'px' },
    { name: 'px in an @media query', ext: '.css', src: '@media (max-width: 760px) {\n  .a { display: none; }\n}', rule: 'px' },
    { name: 'px in SCSS', ext: '.scss', src: '.a { .b { padding: 1.5px; } }', rule: 'px' },
    { name: 'numeric font-size in CSS', ext: '.css', src: '.a { font-size: 14px; }', rule: 'font-size' },
    { name: 'rem font-size in CSS', ext: '.css', src: '.a { font-size: 1rem; }', rule: 'font-size' },
    { name: 'clamp() font-size with literals', ext: '.css', src: '.a { font-size: clamp(1rem, 2vw, 2rem); }', rule: 'font-size' },
    { name: 'font shorthand size', ext: '.css', src: '.a { font: 1rem var(--f); }', rule: 'font-size' },
    { name: 'font-family name in CSS', ext: '.css', src: ".a { font-family: 'Open Sans', var(--x); }", rule: 'font-family' },
    { name: 'generic font-family keyword in CSS', ext: '.css', src: '.a { font-family: sans-serif; }', rule: 'font-family' },
    { name: 'font shorthand family', ext: '.css', src: '.a { font: var(--s) Arial; }', rule: 'font-family' },
    { name: 'hex literal in a .ts string', ext: '.ts', src: "export const BRAND = '#0074c8'", rule: 'color-hex' },
    { name: 'hex literal inside a CSS-in-string', ext: '.ts', src: 'const s = `border: 1px solid #abc`', rule: 'color-hex' },
    { name: 'inline style colour in tsx', ext: '.tsx', src: "const A = () => <p style={{ color: '#fff' }}>x</p>", rule: 'inline-style' },
    { name: 'inline style number in tsx', ext: '.tsx', src: 'const A = () => <p style={{ padding: 8 }}>x</p>', rule: 'inline-style' },
    { name: 'inline style string length in tsx', ext: '.tsx', src: "const A = () => <p style={{ gap: '1rem' }}>x</p>", rule: 'inline-style' },
    { name: 'SVG fill hex in tsx', ext: '.tsx', src: 'const A = () => <svg><path fill="#ff0000" /></svg>', rule: 'svg-paint' },
    { name: 'SVG stroke rgb() in tsx', ext: '.tsx', src: 'const A = () => <svg><path stroke="rgb(0,0,0)" /></svg>', rule: 'svg-paint' },
    { name: 'SVG fill named colour in tsx', ext: '.tsx', src: 'const A = () => <svg><path fill="red" /></svg>', rule: 'svg-paint' },
    { name: 'fontSize number in ts', ext: '.ts', src: 'export const s = { fontSize: 14 }', rule: 'font-size' },
    { name: "fontSize '0.875rem' in tsx", ext: '.tsx', src: "const A = () => <p style={{ fontSize: '0.875rem' }}>x</p>", rule: 'font-size' },
    { name: "fontSize '14px' in ts", ext: '.ts', src: "export const s = { fontSize: '14px' }", rule: 'font-size' },
    { name: 'font-size in a TS string', ext: '.ts', src: "export const s = 'font-size: 12pt'", rule: 'font-size' },
    { name: "fontFamily 'Arial' in ts", ext: '.ts', src: "export const s = { fontFamily: 'Arial' }", rule: 'font-family' },
    { name: 'icon size prop in tsx', ext: '.tsx', src: 'const A = () => <Icon size={14} />', rule: 'icon-size' },
    { name: 'svg width attribute in tsx', ext: '.tsx', src: 'const A = () => <svg width="16" height="16" />', rule: 'icon-size' },
    { name: 'px in a TS template literal', ext: '.ts', src: 'export const q = `(max-width: ${1}px) and (min-width: 40px)`', rule: 'px' },
    { name: 'colour built with "#" + hex at runtime', ext: '.ts', src: "export const c = (h: string) => '#' + h", rule: 'runtime-colour' },
    { name: 'colour built in a template literal with #', ext: '.ts', src: 'export const c = (h: string) => `#${h}`', rule: 'runtime-colour' },
    { name: 'rgb() built in a template literal', ext: '.ts', src: 'export const c = (r: number) => `rgb(${r}, 0, 0)`', rule: 'color-function' },
    { name: 'rgb( built by concatenation', ext: '.ts', src: "export const c = (r: number) => 'rgb(' + r + ',0,0)'", rule: 'runtime-colour' },
    { name: 'arbitrary colour in a className string', ext: '.tsx', src: 'const A = () => <p className="text-[#fff] p-2" />', rule: 'runtime-colour' },
    { name: 'arbitrary rgb colour in a className string', ext: '.tsx', src: 'const A = () => <p className="bg-[rgb(0,0,0)]" />', rule: 'runtime-colour' },
    { name: 'literal animation duration in CSS', ext: '.css', src: '.a { animation: fade-in 240ms ease both; }', rule: 'duration' },
    { name: 'literal transition duration in SCSS', ext: '.scss', src: '.a { transition: color 0.3s ease; }', rule: 'duration' },
    { name: 'literal animation-delay in CSS', ext: '.css', src: '.a { animation-delay: 0.16s; }', rule: 'duration' },
    { name: 'px in a JSX attribute', ext: '.tsx', src: 'const A = () => <div data-x="12px" />', rule: 'px' },
  ]
  for (const c of cases) {
    it(`reports ${c.name} as ${c.rule}`, () => {
      const got = scanSource(c.src, c.ext)
      assert.ok(
        got.some((v) => v.rule === c.rule),
        `expected a ${c.rule} violation in ${JSON.stringify(c.src)}, got ${JSON.stringify(got)}`,
      )
    })
  }

  it('reports the right line number across comments and multi-line values', () => {
    const got = scanSource('/* a\n b */\n.a {\n  margin: 0;\n  color: #fff;\n}', '.css')
    assert.deepEqual(got.map((v) => [v.rule, v.line]), [['color-hex', 5]])
  })

  it('catches a planted literal through the directory walker', () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'guard-tokens-'))
    try {
      fs.mkdirSync(path.join(tmp, 'deep', 'er'), { recursive: true })
      fs.writeFileSync(path.join(tmp, 'deep', 'er', 'planted.css'), '.x {\n  color: #ff0000;\n}\n')
      fs.writeFileSync(path.join(tmp, 'deep', 'planted.d.ts'), "export declare const c: '#00ff00'\n")
      fs.writeFileSync(path.join(tmp, 'clean.css'), '.x { color: var(--ds-basic-color-texticon-default); }\n')
      fs.writeFileSync(path.join(tmp, 'ignored.json'), '{ "c": "#fff" }\n')
      const found = scanDir(tmp)
      assert.deepEqual(
        found.map((v) => `${v.file}:${v.line}:${v.rule}`),
        [`deep${path.sep}er${path.sep}planted.css:2:color-hex`, `deep${path.sep}planted.d.ts:1:color-hex`],
      )
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true })
    }
  })
})

describe('design tokens guard (positive controls: tokens and look-alikes pass)', () => {
  const cases: { name: string; ext: string; src: string }[] = [
    { name: 'colour token', ext: '.css', src: '.a { color: var(--ds-basic-color-texticon-default); }' },
    { name: 'background token', ext: '.css', src: '.a { background: var(--ds-basic-color-surface-default, var(--ds-x)); }' },
    { name: 'transparent, currentColor, inherit, none', ext: '.css', src: '.a { color: currentColor; background: transparent; border-color: inherit; fill: none; }' },
    { name: 'spacing token', ext: '.css', src: '.a { padding: var(--ds-size-100); margin: 0; }' },
    { name: 'spacing token calc', ext: '.css', src: '.a { padding: calc(var(--ds-size-100) * 2); }' },
    { name: 'font-size token', ext: '.css', src: '.a { font-size: var(--wcss-body-sm-font-size); }' },
    { name: 'font-size calc of tokens', ext: '.css', src: '.a { font-size: calc(var(--wcss-body-sm-font-size) * 1.5); }' },
    { name: 'font-family inherit', ext: '.css', src: '.a { font-family: inherit; }' },
    { name: 'font-family token', ext: '.css', src: '.a { font-family: var(--wcss-font-family-default); }' },
    { name: 'font shorthand tokens', ext: '.css', src: '.a { font: var(--wcss-weight) var(--wcss-size) var(--wcss-family); }' },
    { name: 'id selector that looks like hex', ext: '.css', src: '#add, #face { display: block; }\n.a #bad { margin: 0; }' },
    { name: 'url() contents', ext: '.css', src: '.a { background: url("data:image/svg+xml;utf8,<svg fill=\'#fff\' width=\'14px\'/>"); mask: url(a/14px.svg#fff); }' },
    { name: '@import path', ext: '.css', src: '@import "./tokens-14px.css";' },
    { name: 'CSS comment mentioning #fff and 14px', ext: '.css', src: '/* was #fff at 14px, font-family: Arial */\n.a { margin: 0; }' },
    { name: 'SCSS line comment mentioning #fff and 14px', ext: '.scss', src: '// was #fff at 14px\n.a { margin: 0; }' },
    { name: 'hash route link', ext: '.tsx', src: 'const A = () => <a href="#/goals">Goals</a>' },
    { name: 'hash route string', ext: '.ts', src: "export const route = '#/goals'" },
    { name: 'hash anchor that looks like hex', ext: '.tsx', src: 'const A = () => <a href="#add">Add</a>' },
    { name: 'HTML entity &#39;', ext: '.tsx', src: "const A = () => <p>{'It&#39;s'}</p>" },
    { name: 'prose with a hash number', ext: '.tsx', src: 'const A = () => <p>Issue #123 is open</p>' },
    { name: 'TS comments mentioning #fff and 14px', ext: '.ts', src: '// was #fff at 14px\n/* fontSize: 14, fontFamily: "Arial" */\nexport const x = 1' },
    { name: 'URL with // in a string (not a comment)', ext: '.ts', src: "export const u = 'https://example.com/a'; export const c = 'var(--ds-size-100)'" },
    { name: 'fill currentColor', ext: '.tsx', src: 'const A = () => <svg><path fill="currentColor" stroke="none" /></svg>' },
    { name: 'fill var()', ext: '.tsx', src: 'const A = () => <svg><path fill="var(--ds-basic-color-texticon-default)" /></svg>' },
    { name: 'fill via expression', ext: '.tsx', src: 'const A = ({ c }: { c: string }) => <svg><path fill={c} /></svg>' },
    { name: 'inline style with tokens only', ext: '.tsx', src: "const A = ({ p }: { p: string }) => <p style={{ padding: 'var(--ds-size-100)', width: p, color: 'var(--ds-x)' }}>x</p>" },
    { name: 'fontSize token in ts', ext: '.ts', src: "export const s = { fontSize: 'var(--wcss-body-sm-font-size)', fontFamily: 'inherit' }" },
    { name: 'fontFamily token in ts', ext: '.ts', src: "export const s = { fontFamily: 'var(--wcss-font-family-default)' }" },
    { name: 'regex literal with a quote and #fff', ext: '.ts', src: "export const re = /['\"]#fff/g; export const n = 1" },
    { name: 'JSX text apostrophe then a real comment', ext: '.tsx', src: "const A = () => <p>Don't</p>\n// #fff 14px\nexport default A" },
    { name: 'size attribute that is an expression', ext: '.tsx', src: 'const A = ({ s }: { s: string }) => <Icon size={s} />' },
    { name: 'intrinsic img width/height', ext: '.tsx', src: 'const A = () => <img src="/a.svg" alt="" width="72" height="22" />' },
    { name: 'plain numbers in code', ext: '.ts', src: 'export const limit = 14; export const width = 16; export const w = width * 2' },
    { name: 'import paths', ext: '.ts', src: "import x from './font-14px.css'\nimport('./a-#fff.ts')\nexport { y } from './red.ts'\nexport const z = x" },
    { name: 'named colour words outside colour properties', ext: '.css', src: '.a { content: "red"; animation-name: orange; font-weight: var(--x); }' },
  ]
  for (const c of cases) {
    it(`accepts ${c.name}`, () => {
      assert.deepEqual(scanSource(c.src, c.ext), [])
    })
  }
})
