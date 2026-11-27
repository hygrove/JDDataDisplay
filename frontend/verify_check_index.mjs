// 验证脚本索引一致性：磁盘上有哪些检查 ↔ 手册登记了哪些 ↔ 闸门里跑了哪些。
//
// 为什么需要（ai-rules 总纲「优先修检查、再删禁令」）：
//   `docs/ai-rules/verification-gaps.md` 自己记过两轮**索引漂移**（2026-11-06 漏登记 5 道、
//   2026-11-08 靠人补），2026-11-26 第三轮复现（加 `verify_brush_sticky.mjs` 只补了附录 B，
//   真浏览器脚本总数那句还停在「刷单页连真浏览器脚本都没有」）。约定写在手册里却靠人记，
//   就一定会再漂——所以把它变成断言。磁盘文件名是 SSOT，手册与 package.json 是它的缓存。
//
// 四条不变量：
//   ① 磁盘上的每个 verify_* 脚本都在 README 附录 B 登记过（防"加了检查没人知道"）。
//   ② 附录 B 与本表引用的每个脚本都真实存在（防"手册指向已删除的文件"）。
//   ③ 附录 B 标了「已并入 npm run verify」的脚本确实在 npm 链里，标「未并入」的确实不在
//      （防"手册说进了闸门其实没进"，也防脚本进了闸门却藏在未并入段落里）。
//   ④ package.json 的 verify* 指向的文件存在（防改名后 npm run verify 静默少跑一道）。
//
// 运行：npm run verify:index（纯静态，读文件即可，不需 8000、不需 playwright）
import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join } from "node:path";

// npm script 的工作目录恒等于 package 根（frontend/），与其余 verify 脚本口径一致
const ROOT = process.cwd();
const REPO = join(ROOT, "..");
const README = readFileSync(join(REPO, "docs", "ai-rules", "README.md"), "utf8");
const GAPS = readFileSync(join(REPO, "docs", "ai-rules", "verification-gaps.md"), "utf8");
const PKG = JSON.parse(readFileSync(join(ROOT, "package.json"), "utf8"));

let pass = 0;
let fail = 0;
function check(cond, label, detail) {
  if (cond) pass++;
  else {
    fail++;
    console.log(`FAIL ${label}\n  ${detail}`);
  }
}

// ---------- ① 磁盘清单（SSOT） ----------
const FRONT = readdirSync(ROOT)
  .filter((f) => /^verify_.*\.mjs$/.test(f))
  .map((f) => ({ name: f, path: `frontend/${f}` }));
const BACK = readdirSync(join(REPO, "backend", "jobs"))
  .filter((f) => /^verify_.*\.py$/.test(f))
  .map((f) => ({ name: f, path: `backend/jobs/${f}` }));
const ON_DISK = [...FRONT, ...BACK];
check(ON_DISK.length > 20, "磁盘清单非空", `只扫到 ${ON_DISK.length} 个，疑似目录路径算错`);

/** 脚本可能住在 .scratch 工单区（gitignored，手册仍会引用），解析时一并允许。 */
function existsAnywhere(name) {
  return [join(ROOT, name), join(REPO, "backend", "jobs", name), join(REPO, ".scratch", "ops-daily", name)].some(
    (p) => existsSync(p)
  );
}

// ---------- 附录 B 切片：只取「活清单」，已删除段是反面名单 ----------
const appbAll = README.slice(README.indexOf("## 附录 B"), README.indexOf("## 附录 C"));
const cut = appbAll.indexOf("### 已删除");
const APP_B = cut >= 0 ? appbAll.slice(0, cut) : appbAll;
const NAMES = (text) => [...new Set((text.match(/verify_[A-Za-z0-9_]+\.(?:mjs|py)/g) || []))];

// ---------- ① 每个磁盘脚本都要在附录 B 登记 ----------
// 后端脚本在附录 B 里惯用 `python -m backend.jobs.verify_xxx` 的模块写法（无 .py 后缀），
// 所以按**词边界的主名**匹配（⛔ 用裸 substring：`verify_ops_daily` 会被
// `verify_ops_daily_write_api` 满足，改名就漏网）。
for (const { name, path } of ON_DISK) {
  const stem = name.replace(/\.(mjs|py)$/, "");
  check(
    new RegExp(`\\b${stem}\\b`).test(APP_B),
    `${path} 已登记在 README 附录 B`,
    "新增检查脚本后要在附录 B 写一条 bullet（跑法 + 守住什么）"
  );
}

// ---------- ② 两处手册引用的脚本必须真实存在 ----------
for (const [doc, text] of [["README 附录 B", APP_B], ["verification-gaps 映射表", GAPS]]) {
  for (const name of NAMES(text)) {
    check(existsAnywhere(name), `${doc} 引用的 ${name} 仍存在`, "手册指向了已改名/已删除的脚本，按代码为准修正该处");
  }
}

// ---------- ③ 附录 B 的「已并入 / 未并入 npm run verify」声明与 package.json 对得上 ----------
// 源文件 = script 值里**第一个** verify_*.mjs：esbuild 的 `--outfile=node_modules/.cache/xxx.mjs`
// 是打包产物名（verify_brush.mjs 这种），拿它当源文件会误报"文件不存在"。
const chainSources = new Set(
  Object.entries(PKG.scripts || {})
    .filter(([k]) => k.startsWith("verify"))
    .map(([, v]) => (v.match(/verify_[A-Za-z0-9_]+\.mjs/) || [])[0])
    .filter(Boolean)
);
// 按 ### 小节切块：小节标题决定该段列出的脚本该不该进闸门
const blocks = APP_B.split(/^### /m).slice(1).map((chunk) => {
  const heading = chunk.split("\n")[0];
  return { heading: heading.trim(), text: chunk, wired: /已并入/.test(heading), manual: /未并入/.test(heading) };
});
for (const block of blocks) {
  for (const name of NAMES(block.text).filter((n) => n.endsWith(".mjs"))) {
    if (block.wired)
      check(chainSources.has(name), `${name} 确实在 npm run verify 链里`, `附录 B 把它列在「${block.heading}」，但 package.json 没有跑它`);
    if (block.manual)
      check(!chainSources.has(name), `${name} 确实未进闸门`, `附录 B 标了「${block.heading}」，却出现在 npm 链里，说明该段已过时`);
  }
}

// ---------- ④ npm 链指向的源文件存在 ----------
for (const name of chainSources) {
  check(existsSync(join(ROOT, name)), `npm run verify 指向的 ${name} 存在`, "改名或删除脚本时同步改 package.json scripts");
}

console.log(`\n合计：PASS ${pass} / FAIL ${fail}`);
if (fail) {
  console.log("验证失败 ❌");
  process.exit(1);
}
console.log("全部通过 ✅");
