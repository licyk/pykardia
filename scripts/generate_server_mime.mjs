// Regenerate from a kardia checkout prepared with its server:prepare script.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const cordis = resolve(process.argv[2], "cordis");
const require = createRequire(join(cordis, "package.json"));
const ts = require("typescript");
const mime = require("mime-types");
const source = readFileSync(join(cordis, "node_modules/file-type/core.js"), "utf8");
if (createHash("sha256").update(source).digest("hex") !== "fd5545e36fb476c1bb76d77e4eea12997fb4bc3fda559e4c36b1e2b3036b081f") {
  throw Error("Review the upstream container readers before regenerating for this file-type version");
}
const file = ts.createSourceFile("core.js", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
const parser = file.statements.find(ts.isClassDeclaration);
function property(obj, name) {
  return obj?.properties.find((p) => p.name.getText(file) === name)?.initializer;
}
function literal(bytes) {
  return 'b"' + Array.from(bytes, (n) => n >= 32 && n < 127 && n !== 34 && n !== 92
    ? String.fromCharCode(n) : "\\x" + n.toString(16).padStart(2, "0")).join("") + '"';
}
function expression(n) {
  const raw = n.getText(file);
  if (ts.isParenthesizedExpression(n)) return "(" + expression(n.expression) + ")";
  if (ts.isNumericLiteral(n)) return n.text;
  if (ts.isBinaryExpression(n)) {
    const op = n.operatorToken.getText(file);
    return "(" + expression(n.left) + " " + ({"===":"==","!==":"!=","&&":"and","||":"or"}[op] ?? op) + " " + expression(n.right) + ")";
  }
  if (raw === "this.buffer.length") return "len(b)";
  if (ts.isElementAccessExpression(n)) return "b[" + expression(n.argumentExpression) + "]";
  if (ts.isCallExpression(n)) {
    const callee = n.expression.getText(file);
    if (callee === "this.check" || callee === "this.checkString") {
      const [sig, opts] = n.arguments;
      const bytes = ts.isStringLiteral(sig) ? Buffer.from(sig.text, "latin1") : sig.elements.map(e => Number(e.text));
      const offset = property(opts, "offset")?.text ?? "0";
      const mask = property(opts, "mask");
      if (mask) return "masked(b, " + literal(bytes) + ", " + offset + ", " + literal(mask.elements.map(e=>Number(e.text))) + ")";
      return "b.startswith(" + literal(bytes) + (offset === "0" ? "" : ", " + offset) + ")";
    }
    if (callee === "tarHeaderChecksumMatches") return "tar(b)";
    if (callee.includes(".some")) return "b[6] in (10, 13, 9, 32, 0)";
  }
  throw Error("Unrecognized signature expression " + raw);
}
// These bodies inspect container structures or move the input cursor.
const readers = new Map([
  ["this.tokenizer.ignore(3)", "await p.skip(3)\nreturn await confident(p)"],
  ["id3HeaderLength", "await p.skip(6)\nsize = await p.read(4)\nawait p.skip((size[0] << 21) | (size[1] << 14) | (size[2] << 7) | (size[3] & 127))\nreturn await detect(p)"],
  ["new ZipHandler", "return await p.zip()"],
  ["const type = new Uint8Array(8)", "return await p.ogg()"],
  ["const skipBytes = 1350", "return await p.pdf()"],
  ["readTiffHeader(false)", 'if value := await p.tiff(b, "little"):\n    return value'],
  ["readTiffHeader(true)", 'if value := await p.tiff(b, "big"):\n    return value'],
  ["async function readField", "return await p.ebml()"],
  ["const version = new Token.StringType", 'if b[2:6].strip().isdigit() and 1000 <= int(b[2:6]) <= 1050:\n    return "image/vnd.dwg"'],
  ["const string = await tokenizer.readToken", 'await p.skip(8)\nreturn "application/x-deb" if await p.read(13) == b"debian-binary" else "application/x-unix-archive"'],
  ["async function readChunkHeader", "return await p.png()"],
  ["const brandMajor", "return brand(b[8:12])"],
  ["async function readHeader", "return await p.asf()"],
  ["// JPEG-2000 family", 'await p.skip(20)\nreturn {b"jp2 ": "image/jp2", b"jpx ": "image/jpx", b"jpm ": "image/jpm", b"mjp2": "image/mj2"}.get(await p.read(4))'],
  ["const jsonSize", 'if asar(b):\n    return "application/x-asar"'],
]);
function indent(s) { return s.split("\n").map(line => "    " + line).join("\n"); }
function statement(n) {
  if (ts.isBlock(n)) return n.statements.map(statement).join("\n");
  if (ts.isIfStatement(n)) {
    const branch = n.thenStatement.getText(file);
    const body = [...readers].find(([key]) => branch.includes(key))?.[1] ?? statement(n.thenStatement);
    return "if " + expression(n.expression) + ":\n" + indent(body) + (n.elseStatement ? "\nelse:\n" + indent(statement(n.elseStatement)) : "");
  }
  if (ts.isReturnStatement(n)) {
    const type = n.expression && ts.isObjectLiteralExpression(n.expression) && property(n.expression, "mime");
    if (type) return "return " + JSON.stringify(type.text);
    if (!n.expression || n.expression.getText(file) === "undefined") return "return None";
  }
  if (n.getText(file).includes("tokenizer.peekBuffer")) {
    const size = n.getText(file).match(/(?:length: |Math.min\()(12|24|256|512|8)/)?.[1];
    if (size) return "b = (await p.peek(" + size + ")).ljust(4100, b'\\0')";
  }
  throw Error("Unrecognized signature statement " + n.getText(file));
}
let output = '"""Generated file-type signatures. Regenerate with scripts/generate_server_mime.mjs."""\n\nfrom pykardia.server_static.probe import Probe, asar, brand, masked, tar\n\n';
for (const [name, fn] of [["detectConfident","confident"],["detectImprecise","imprecise"]]) {
  const method = parser.members.find(m=>m.name?.getText(file) === name);
  const steps = method.initializer.body.statements.filter(n=>ts.isIfStatement(n) || ts.isExpressionStatement(n) && n.getText(file).includes("tokenizer.peekBuffer"));
  if (fn === "confident") steps.shift();
  output += "async def " + fn + "(p: Probe) -> str | None:\n    \"\"\"Match " + fn + " signatures in upstream order.\"\"\"\n" + indent(steps.map(statement).join("\n") + "\nreturn None") + "\n\n";
}
output += 'async def detect(p: Probe) -> str | None:\n    """Try weaker signatures only while still at the original stream position."""\n    pos = p.position\n    mime = await confident(p)\n    return mime if mime or p.position != pos else await imprecise(p)\n';
const target = join(root,"pykardia/server_static/signatures.py");
writeFileSync(target, output);
execFileSync("ruff", ["format",target]);
const cases = file.statements.find(n=>ts.isFunctionDeclaration(n) && n.name?.text==="getFileTypeFromMimeType").body.statements[0].caseBlock.clauses;
let mapping = '"""Generated Cordis extension and archive MIME mappings."""\n# ruff: noqa: E501\n\nEXTENSIONS = {\n';
for (const ext of Object.keys(mime.types).sort()) mapping += "    " + JSON.stringify(ext) + ": " + JSON.stringify(mime.contentType(ext)) + ",\n";
mapping += "}\n\nARCHIVES = {\n";
for (const c of cases.filter(ts.isCaseClause)) mapping += "    " + JSON.stringify(c.expression.text) + ": " + JSON.stringify(property(c.statements[0].expression,"mime").text) + ",\n";
mapping += "}\n";
const types = join(root,"pykardia/server/mime.py");
writeFileSync(types,mapping);
execFileSync("ruff",["format",types]);
