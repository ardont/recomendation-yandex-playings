"""Install only the local Codex MCP bridge stanza; never print or store an API key in TOML.
Python 3.11+ and Node 22+ (node --env-file). Defaults to dry-run.
"""
import argparse, datetime, json, os, shutil, stat, tempfile, tomllib
from pathlib import Path

HERE=Path(__file__).resolve().parent
def private(path):
    if path.is_symlink(): raise ValueError(f"Refusing symlink: {path}")
    if path.exists() and os.name!="nt" and stat.S_IMODE(path.stat().st_mode)&0o077:
        raise ValueError(f"File must be owner-only (chmod 600): {path}")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",type=Path,default=Path.home()/".codex/config.toml")
    p.add_argument("--env-file",type=Path,default=Path.home()/".config/aggen-messivo/bridge.env")
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    if not (HERE/"server.mjs").is_file(): raise ValueError("Missing server.mjs")
    node=shutil.which("node")
    if not node: raise ValueError("Node is not installed")
    cfg=a.config.expanduser().absolute(); env=a.env_file.expanduser().absolute()
    if cfg.is_symlink(): raise ValueError("Refusing to overwrite symlinked Codex config")
    private(env)
    if env.is_relative_to(HERE.parent): raise ValueError("Secret env file must be outside bridge repository")
    old=cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    existing=tomllib.loads(old)
    stanza={"command":node,"args":["--env-file="+str(env),str(HERE/"server.mjs")]}
    if "aggen_bridge" in existing.get("mcp_servers",{}):
        if all(existing["mcp_servers"]["aggen_bridge"].get(k)==v for k,v in stanza.items()):
            print("Bridge already configured; no change");return 0
        raise ValueError("An existing aggen_bridge stanza differs; inspect it manually, no overwrite")
    line=lambda v:json.dumps(v,ensure_ascii=True)
    suffix="\n\n[mcp_servers.aggen_bridge]\ncommand = "+line(node)+"\nargs = ["+", ".join(line(x) for x in stanza["args"])+"]\n"
    new=old.rstrip()+"\n"+suffix
    tomllib.loads(new)
    print("Codex config:",cfg)
    print("Private env file:",env)
    print("Only aggen_bridge will be appended. No model provider or existing MCP entries changed.")
    if not a.apply:
        print("Dry run. Rerun --apply to write.");return 0
    env.parent.mkdir(parents=True,exist_ok=True)
    if not env.exists():
        fd=os.open(env,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"w",encoding="utf-8") as f:f.write((HERE/"env.example").read_text())
        print("Blank env template created. Set rotated key locally with your editor.")
    cfg.parent.mkdir(parents=True,exist_ok=True)
    if cfg.exists():
        backup=cfg.with_name(cfg.name+".aggen-backup-"+datetime.datetime.now().strftime("%Y%m%d%H%M%S%f"))
        fd=os.open(backup,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"w",encoding="utf-8") as f:f.write(old)
        print("Private backup:",backup)
    fd,tmp=tempfile.mkstemp(prefix=".aggen-",dir=cfg.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:f.write(new)
        os.replace(tmp,cfg)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    print("Config written. Restart local Codex; codex mcp list; call swarm_status.")
    return 0
if __name__=="__main__": raise SystemExit(main())
