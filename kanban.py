#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kanban Minimalista do Projeto — Servidor Local & Plugin para Maestri.

Servidor HTTP nativo em Python, leve (zero Docker, zero npm), anti-colisão de portas,
integrado diretamente com o arquivo `.kanban/board.json` na raiz do projeto ativo.
Suporta arquivamento de sprints finalizadas e limpeza da coluna de concluídos.
"""

import argparse
import http.server
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

RAIZ = Path(__file__).resolve().parent
PASTA_PUBLICO = RAIZ / "publico"
PORTA_PADRAO = 3334
FLAGS_SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ESTADO = {
    "porta_ativa": PORTA_PADRAO,
    "projeto_dir": None,
}


def localizar_projeto_ativo(caminho_informado=None):
    """Descobre a raiz do projeto ativo."""
    if caminho_informado:
        p = Path(caminho_informado).resolve()
        if p.exists():
            return p

    env_proj = os.environ.get("MAESTRI_PROJECT_DIR") or os.environ.get("PROJECT_DIR")
    if env_proj and Path(env_proj).exists():
        return Path(env_proj).resolve()

    cwd = Path.cwd().resolve()
    for pasta in [cwd, *cwd.parents]:
        if (pasta / ".kanban").exists() or (pasta / ".agents").exists() or (pasta / ".git").exists():
            return pasta

    candidatos = [
        Path("S:/DEV/test-maestri"),
        Path("S:/DEV/minerva-workspace"),
        Path("S:/DEV/agents"),
    ]
    for c in candidatos:
        if c.exists():
            return c

    return cwd


def obter_ou_criar_board(projeto_dir):
    """Lê .kanban/board.json ou cria o quadro inicial limpo."""
    pasta_kanban = projeto_dir / ".kanban"
    pasta_kanban.mkdir(parents=True, exist_ok=True)
    board_path = pasta_kanban / "board.json"

    if board_path.exists():
        try:
            return json.loads(board_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            pass

    nome_proj = projeto_dir.name or "Projeto"
    agora = datetime.now(timezone.utc).isoformat()
    novo_board = {
        "versao": 2,
        "workspace": str(projeto_dir),
        "titulo": f"Kanban: {nome_proj}",
        "atualizadoEm": agora,
        "sprint_atual": "Sprint 1",
        "sprints_arquivadas": [],
        "colunas": [
            {"id": "col-backlog", "titulo": "Backlog", "cor": "#64748b"},
            {"id": "col-todo", "titulo": "A Fazer", "cor": "#38bdf8"},
            {"id": "col-progresso", "titulo": "Em Progresso", "cor": "#fbbf24"},
            {"id": "col-revisao", "titulo": "Revisão", "cor": "#a855f7"},
            {"id": "col-concluido", "titulo": "Concluído", "cor": "#22c55e"},
        ],
        "cartoes": [
            {
                "id": "card-01",
                "colunaId": "col-todo",
                "titulo": "KB-001: Alinhamento de Arquitetura e Escopo",
                "descricao": "Definição de especificações técnicas, ADRs e regras do projeto com a Minerva",
                "prioridade": "alta",
                "agente": "Minerva",
                "etiquetas": ["arquitetura", "planejamento"],
                "sprint": "Sprint 1",
                "criadoEm": agora,
                "checklist": [
                    {"texto": "Definir requisitos e escopo do MVP", "concluido": True},
                    {"texto": "Registrar ADR inicial em docs/adr/", "concluido": False},
                    {"texto": "Recrutar terminais do Team CODES", "concluido": False},
                ],
            }
        ],
    }

    gravar_atomico(board_path, json.dumps(novo_board, ensure_ascii=False, indent=2))
    return novo_board


def salvar_board(projeto_dir, dados):
    """Salva .kanban/board.json de forma atômica."""
    pasta_kanban = projeto_dir / ".kanban"
    pasta_kanban.mkdir(parents=True, exist_ok=True)
    board_path = pasta_kanban / "board.json"

    dados["atualizadoEm"] = datetime.now(timezone.utc).isoformat()
    dados["workspace"] = str(projeto_dir)
    gravar_atomico(board_path, json.dumps(dados, ensure_ascii=False, indent=2))


def arquivar_sprint(projeto_dir, nome_sprint=None):
    """Arquiva todas as tarefas concluídas em uma sprint finalizada e limpa a coluna de concluídos."""
    board = obter_ou_criar_board(projeto_dir)
    cartoes = board.get("cartoes") or []
    sprints_antigas = board.get("sprints_arquivadas") or []

    concluidos = [c for c in cartoes if c.get("colunaId") == "col-concluido"]
    restantes = [c for c in cartoes if c.get("colunaId") != "col-concluido"]

    sprint_nome = nome_sprint or board.get("sprint_atual") or f"Sprint {len(sprints_antigas) + 1}"
    agora = datetime.now(timezone.utc).isoformat()

    registro_sprint = {
        "id": f"sprint-{int(time.time())}",
        "nome": sprint_nome,
        "arquivadaEm": agora,
        "total_tarefas": len(concluidos),
        "tarefas": concluidos,
    }

    sprints_antigas.append(registro_sprint)
    board["sprints_arquivadas"] = sprints_antigas
    board["cartoes"] = restantes

    # Avança contador da sprint atual
    match_num = re.search(r"\d+", sprint_nome)
    if match_num:
        prox_num = int(match_num.group(0)) + 1
        board["sprint_atual"] = re.sub(r"\d+", str(prox_num), sprint_nome)
    else:
        board["sprint_atual"] = f"Sprint {len(sprints_antigas) + 1}"

    salvar_board(projeto_dir, board)
    return registro_sprint


def gravar_atomico(caminho, texto):
    """Grava em arquivo temporário e renomeia para evitar leituras pela metade."""
    caminho = Path(caminho)
    tmp = caminho.with_suffix(".tmp." + str(os.getpid()))
    try:
        tmp.write_text(texto, encoding="utf-8")
        tmp.replace(caminho)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        caminho.write_text(texto, encoding="utf-8")


def porta_em_uso(porta):
    """Verifica se a porta está em uso no host."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", porta)) == 0


def _caminhos_iguais(a, b):
    if not a or not b:
        return False
    try:
        pa = str(Path(a).resolve())
        pb = str(Path(b).resolve())
        return pa.lower() == pb.lower() if sys.platform == "win32" else pa == pb
    except Exception:
        return str(a).strip().lower() == str(b).strip().lower()


def consultar_health_kanban(porta):
    try:
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{porta}/health")
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("servico") == "kanban-agents":
                    return data
    except Exception:
        pass
    return None


def _arquivo_portas_projeto(projeto_dir):
    """Usa .maestri/ports.json apenas no Maestri; caso contrario salva em .agents/ports.json."""
    rt_file = projeto_dir / ".agents" / "runtime.json"
    em_maestri = bool(os.environ.get("MAESTRI_PIPE")) or (projeto_dir / ".maestri" / "roles").is_dir()
    if rt_file.is_file() and not os.environ.get("MAESTRI_PIPE"):
        try:
            rt = json.loads(rt_file.read_text(encoding="utf-8-sig", errors="ignore"))
            em_maestri = rt.get("host") == "maestri"
        except Exception:
            pass
    if em_maestri:
        return projeto_dir / ".maestri" / "ports.json"
    return projeto_dir / ".agents" / "ports.json"


def achar_porta_inteligente(porta_base, projeto_dir):
    """Reutiliza a porta apenas se já for Kanban DESTE projeto; caso contrário avança para próxima porta livre."""
    portas_cand = []
    for ports_file in (projeto_dir / ".agents" / "ports.json", projeto_dir / ".maestri" / "ports.json"):
        if ports_file.exists():
            try:
                salvo = json.loads(ports_file.read_text(encoding="utf-8", errors="ignore"))
                p_salva = int((salvo.get("kanban") or {}).get("porta") or salvo.get("kanban_porta") or 0)
                if p_salva and p_salva not in portas_cand:
                    portas_cand.append(p_salva)
            except Exception:
                pass
    for offset in range(40):
        pc = porta_base + offset
        if pc not in portas_cand:
            portas_cand.append(pc)

    # 1. Primeiro verifica se já existe Kanban ativo para ESTE projeto
    for porta_teste in portas_cand:
        if porta_em_uso(porta_teste):
            data = consultar_health_kanban(porta_teste)
            if data and _caminhos_iguais(data.get("projeto"), projeto_dir):
                return porta_teste, True

    # 2. Caso contrário, retorna a primeira porta livre (nunca colide com outro projeto ou Painel)
    for porta_teste in portas_cand:
        if not porta_em_uso(porta_teste):
            return porta_teste, False

    return porta_base + 99, False


class ServidorTCPExclusivo(socketserver.ThreadingTCPServer):
    allow_reuse_address = True

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.allow_reuse_address = False
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


class HandlerKanban(http.server.SimpleHTTPRequestHandler):
    """Handler REST + arquivos estáticos do Kanban Minimalista."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(PASTA_PUBLICO), **kwargs)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        url_parsed = urlparse(self.path)
        caminho = url_parsed.path

        if caminho in ("/", ""):
            self.path = "/index.html"
            return super().do_GET()

        if caminho == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "status": "ok",
                        "servico": "kanban-agents",
                        "porta": ESTADO["porta_ativa"],
                        "projeto": str(ESTADO["projeto_dir"]),
                    }
                ).encode("utf-8")
            )
            return

        if caminho == "/api/kanban":
            proj = ESTADO["projeto_dir"] or localizar_projeto_ativo()
            board = obter_ou_criar_board(proj)
            corpo = json.dumps(board, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(corpo)
            return

        if caminho == "/api/kanban/sprints":
            proj = ESTADO["projeto_dir"] or localizar_projeto_ativo()
            board = obter_ou_criar_board(proj)
            sprints = board.get("sprints_arquivadas", [])
            corpo = json.dumps(sprints, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(corpo)
            return

        super().do_GET()

    def do_POST(self):
        url_parsed = urlparse(self.path)
        caminho = url_parsed.path

        if caminho == "/api/kanban":
            try:
                tamanho = int(self.headers.get("Content-Length", 0))
                payload_bruto = self.rfile.read(tamanho)
                dados_recebidos = json.loads(payload_bruto.decode("utf-8"))
                proj = ESTADO["projeto_dir"] or localizar_projeto_ativo()
                salvar_board(proj, dados_recebidos)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "erro": str(e)}).encode("utf-8"))
            return

        if caminho == "/api/kanban/arquivar":
            try:
                tamanho = int(self.headers.get("Content-Length", 0))
                payload_bruto = self.rfile.read(tamanho) if tamanho > 0 else b"{}"
                corpo = json.loads(payload_bruto.decode("utf-8")) if payload_bruto else {}
                proj = ESTADO["projeto_dir"] or localizar_projeto_ativo()
                nome_sprint = corpo.get("nome_sprint")
                resultado = arquivar_sprint(proj, nome_sprint)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "arquivado": resultado}, ensure_ascii=False).encode("utf-8"))
            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": False, "erro": str(e)}).encode("utf-8"))
            return

        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):
        pass


def registrar_porta_projeto(projeto_dir, porta):
    """Atualiza ports.json (.maestri/ no Maestri ou .agents/ fora dele) com a porta do Kanban."""
    try:
        ports_file = _arquivo_portas_projeto(projeto_dir)
        ports_file.parent.mkdir(parents=True, exist_ok=True)
        dados_portas = {}
        if ports_file.exists():
            try:
                dados_portas = json.loads(ports_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        dados_portas["kanban_porta"] = porta
        dados_portas["kanban_url"] = f"http://localhost:{porta}/"
        dados_portas["kanban"] = {
            "porta": porta,
            "url": f"http://localhost:{porta}",
            "atualizadoEm": datetime.now(timezone.utc).isoformat(),
        }
        gravar_atomico(ports_file, json.dumps(dados_portas, indent=2))
    except Exception:
        pass


def abrir_portal_maestri(url, titulo="Kanban"):
    """Tenta abrir ou recarregar o portal existente no Maestri Canvas sem duplicar janelas."""
    try:
        from shutil import which
        cli = os.environ.get("MAESTRI_CLI") or which("maestri") or which("maestri.exe")
        if not cli:
            for mac_cand in [
                Path("/Applications/Maestri.app/Contents/Resources/cli/maestri"),
                Path.home() / "Applications" / "Maestri.app" / "Contents" / "Resources" / "cli" / "maestri",
            ]:
                if mac_cand.exists():
                    cli = str(mac_cand)
                    break
        if not cli:
            try:
                appimage_bins = sorted(
                    Path("/tmp").glob(".mount_Maestr*/resources/cli/maestri"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if appimage_bins:
                    cli = str(appimage_bins[0])
            except Exception:
                pass
        if not cli and sys.platform == "win32":
            local_app_data = os.environ.get("LOCALAPPDATA", "")
            if local_app_data:
                c = Path(local_app_data) / "Programs" / "Maestri" / "resources" / "cli" / "maestri.exe"
                if c.exists():
                    cli = str(c)
        if cli:
            env = os.environ.copy()
            if not env.get("MAESTRI_SOCKET"):
                try:
                    socks = sorted(Path("/tmp").glob("maestri-*/maestri.sock"), key=lambda p: p.stat().st_mtime, reverse=True)
                    if socks:
                        env["MAESTRI_SOCKET"] = str(socks[0])
                except Exception:
                    pass

            existente = None
            try:
                p_list = subprocess.run(
                    [cli, "list"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    creationflags=FLAGS_SEM_JANELA,
                    timeout=4,
                )
                if p_list.returncode == 0 and p_list.stdout:
                    em_portais = False
                    for linha in p_list.stdout.splitlines():
                        s = linha.strip()
                        sl = s.lower()
                        if not s.startswith("-"):
                            if "portal" in sl:
                                em_portais = True
                            elif s.endswith(":"):
                                em_portais = False
                            continue
                        if not em_portais:
                            continue
                        m = re.search(r'name:\s*"([^"]+)"(?:\s*-\s*url:\s*(\S+))?', s)
                        if m:
                            p_nome = m.group(1).strip()
                            p_url = (m.group(2) or "").strip()
                            if p_nome.lower() == titulo.lower() or ":3334" in p_url or "kanban" in p_nome.lower():
                                existente = (p_nome, p_url)
                                break
            except Exception:
                pass

            if not existente:
                maestri_dir = Path(os.environ.get("MAESTRI_DATA_DIR") or (Path.home() / ".maestri"))
                for wf in sorted((maestri_dir / "workspaces").glob("*/workspace.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]:
                    try:
                        payload = (json.loads(wf.read_text(encoding="utf-8", errors="ignore")).get("payload") or {})
                        for node in payload.get("nodes") or []:
                            p_obj = ((node.get("content") or {}).get("portal") or {}).get("_0")
                            if p_obj and not p_obj.get("isUnloaded"):
                                p_nome = str(p_obj.get("name") or "").strip()
                                p_url = str(p_obj.get("currentURL") or ((p_obj.get("source") or {}).get("url") or {}).get("_0") or "").strip()
                                if p_nome and (p_nome.lower() == titulo.lower() or ":3334" in p_url or "kanban" in p_nome.lower()):
                                    existente = (p_nome, p_url)
                                    break
                        if existente:
                            break
                    except Exception:
                        pass

            if existente:
                p_nome, p_url = existente
                if p_url and p_url.rstrip("/") != url.rstrip("/"):
                    subprocess.run(
                        [cli, "portal", "edit", p_nome, "--url", url],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        env=env,
                        creationflags=FLAGS_SEM_JANELA,
                        timeout=4,
                    )
                subprocess.run(
                    [cli, "portal", "reload", p_nome],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    creationflags=FLAGS_SEM_JANELA,
                    timeout=4,
                )
                return True

            subprocess.run(
                [cli, "portal", "create", url, titulo],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=FLAGS_SEM_JANELA,
                timeout=5,
            )
            return True
    except Exception:
        pass
    return False


def main():
    parser = argparse.ArgumentParser(description="Servidor do Kanban Minimalista para Maestri")
    parser.add_argument("--porta", type=int, default=PORTA_PADRAO, help="Porta HTTP (padrão: 3334)")
    parser.add_argument("--projeto", type=str, default=None, help="Caminho da raiz do projeto")
    parser.add_argument("--sem-portal", action="store_true", help="Não tenta abrir portal no Maestri")
    parser.add_argument("--ensure", action="store_true", help="Sai se já houver Kanban ativo para este mesmo projeto")
    parser.add_argument(
        "--navegador", "--browser", dest="navegador", action="store_true", help="Abre automaticamente o Kanban no navegador padrão"
    )
    args = parser.parse_args()

    projeto = localizar_projeto_ativo(args.projeto)
    ESTADO["projeto_dir"] = projeto

    porta, ja_ativo = achar_porta_inteligente(args.porta, projeto)
    ESTADO["porta_ativa"] = porta
    if ja_ativo:
        print(f"[+] Kanban deste projeto já está ativo em http://localhost:{porta}/ ({projeto})")
        return

    # Garante que o quadro inicial exista
    obter_ou_criar_board(projeto)
    registrar_porta_projeto(projeto, porta)

    print(f"============================================================")
    print(f"  📋 Kanban Minimalista para Maestri")
    print(f"  🌐 URL: http://localhost:{porta}/")
    print(f"  📁 Projeto Ativo: {projeto}")
    print(f"  💾 Dados: {projeto / '.kanban' / 'board.json'}")
    print(f"============================================================")

    url_portal = f"http://localhost:{porta}/"
    if not args.sem_portal:
        abrir_portal_maestri(url_portal, "Kanban")

    if args.navegador:
        print("[+] Abrindo Kanban no seu navegador...")
        try:
            import webbrowser
            webbrowser.open(url_portal)
            print("  ✔ Navegador aberto em:", url_portal)
        except Exception as e:
            print(f"  [-] Erro ao abrir navegador: {e}")

    try:
        srv = ServidorTCPExclusivo(("0.0.0.0", porta), HandlerKanban)
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[+] Encerrando Kanban.")
    except Exception as e:
        print(f"[-] Erro fatal no servidor: {e}")


if __name__ == "__main__":
    main()
