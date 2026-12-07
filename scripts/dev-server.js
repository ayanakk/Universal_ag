// Starts uvicorn with the venv's Python on any OS (the Windows-only proactor
// loop is added only on win32).
const { spawn } = require("child_process");
const path = require("path");

const win = process.platform === "win32";
const python = path.join("venv", win ? "Scripts" : "bin", win ? "python.exe" : "python");
const args = ["-m", "uvicorn", "server.main:app", "--reload", "--reload-dir", "server", "--port", "3001"];
if (win) args.push("--loop", "server.loop:proactor_loop");

const child = spawn(python, args, { stdio: "inherit" });
child.on("exit", (code) => process.exit(code ?? 0));
