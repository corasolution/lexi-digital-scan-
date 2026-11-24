// Build a Tauri v2 static update manifest (latest.json) from one platform's bundle folder,
// merging with an existing latest.json so each OS's CI job can add its own platform.
// Layout shared by every Lexi app (docs/LEXI_PLATFORM.md §4):  <app>/<version>/<os-cpu>/<file>  +  <app>/latest.json
//   node scripts/update-manifest.mjs <bundle dir> <out root> <public base URL> <app id> <version>
import { copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { basename, join } from "node:path";
import { arch, platform } from "node:os";

const [bundle, outRoot, baseUrl, app, version] = process.argv.slice(2);
if (!version) { console.error("usage: update-manifest.mjs <bundle> <out-root> <base-url> <app> <version>"); process.exit(2); }
const walk = (d) => readdirSync(d).flatMap((f) => (statSync(join(d, f)).isDirectory() ? walk(join(d, f)) : [join(d, f)]));
const os = { win32: "windows", darwin: "darwin", linux: "linux" }[platform()];
const cpu = { x64: "x86_64", arm64: "aarch64" }[arch()];
// the updater artifact per OS: NSIS .exe (Windows), .app.tar.gz (macOS), .AppImage (Linux)
const pick = (f) => (os === "windows" ? f.endsWith("-setup.exe") : os === "darwin" ? f.endsWith(".app.tar.gz") : f.endsWith(".AppImage"));
const art = walk(bundle).find((f) => pick(f) && existsSync(f + ".sig"));
if (!art) { console.error(`no signed updater artifact (+ .sig) in ${bundle} — was createUpdaterArtifacts on and the key set?`); process.exit(1); }
const target = `${os}-${cpu}`;
const fileDir = join(outRoot, app, version, target);
mkdirSync(fileDir, { recursive: true });
copyFileSync(art, join(fileDir, basename(art)));
copyFileSync(art + ".sig", join(fileDir, basename(art) + ".sig"));
const manifestPath = join(outRoot, app, "latest.json");
const m = existsSync(manifestPath) ? JSON.parse(readFileSync(manifestPath, "utf8")) : {};
if (m.version && m.version !== version) for (const k of Object.keys(m.platforms ?? {})) delete m.platforms[k];
m.version = version;
m.pub_date = new Date().toISOString();
m.notes ??= `${app} ${version}`;
m.platforms = { ...(m.platforms ?? {}), [target]: { signature: readFileSync(art + ".sig", "utf8").trim(),
  url: `${baseUrl.replace(/\/$/, "")}/${app}/${version}/${target}/${encodeURIComponent(basename(art))}` } };
writeFileSync(manifestPath, JSON.stringify(m, null, 2));
console.log(`${manifestPath}: ${target} → ${app}/${version}/${target}/${basename(art)}`);
