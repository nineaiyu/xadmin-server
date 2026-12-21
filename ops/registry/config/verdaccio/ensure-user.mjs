// 在 verdaccio 镜像内一次性执行：从 stdin 读取 "用户名\n口令" 并幂等写入 htpasswd。
// 使用镜像自带的 bcryptjs，避免在宿主机安装额外依赖。
import bcrypt from "/usr/local/lib/node_modules/verdaccio/node_modules/bcryptjs/index.js";
import fs from "node:fs";

const input = fs.readFileSync(0, "utf8").split(/\r?\n/);
const user = input[0] || "";
const pass = input[1] || "";
if (!user || !pass) {
  console.error("missing username/password on stdin");
  process.exit(1);
}

const file = "/verdaccio/storage/htpasswd";
const lines = fs.existsSync(file)
  ? fs
      .readFileSync(file, "utf8")
      .split("\n")
      .filter((line) => line && !line.startsWith(`${user}:`))
  : [];
lines.push(`${user}:${bcrypt.hashSync(pass, 10)}`);
fs.writeFileSync(file, `${lines.join("\n")}\n`, { mode: 0o640 });
console.log(`verdaccio user ensured: ${user}`);
