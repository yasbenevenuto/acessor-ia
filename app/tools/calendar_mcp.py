"""
Ponte entre o agente de agenda (SÍNCRONO) e o MCP do Google Calendar (ASSÍNCRONO).

Por que isso existe
-------------------
O grafo do Assessor.IA roda tudo de forma síncrona (agente.invoke(...)), mas as
tools que vêm de um servidor MCP são assíncronas: chamá-las num .invoke() normal
dá erro. Em vez de converter o projeto inteiro para async, este módulo:

  1. sobe o servidor MCP (@cocal/google-calendar-mcp, via npx) UMA vez, num
     processo filho (stdio), dentro de uma thread própria com event loop próprio;
  2. mantém a sessão aberta enquanto o app roda (subir o npx a cada mensagem
     custaria vários segundos);
  3. expõe cada tool do Calendar como uma tool SÍNCRONA comum, que por baixo
     despacha a chamada para o event loop dessa thread e espera o resultado.

A conexão é PREGUIÇOSA: nada é iniciado no import nem no startup do FastAPI. O
servidor só sobe na primeira mensagem que chegar na rota "agenda". Se o Calendar
estiver indisponível, o app continua de pé e só a agenda devolve um aviso.

Pré-requisitos (uma vez só): veja o passo a passo no .env.example.
"""

import asyncio
import atexit
import json
import logging
import os
import shutil
import tempfile
import threading
from concurrent.futures import TimeoutError as FuturoTimeout
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool, ToolException

from app.core.config import (
    BASE_DIR,
    GOOGLE_CALENDAR_MCP_TOKEN_JSON,
    GOOGLE_CALENDAR_MCP_TOKEN_PATH,
    GOOGLE_OAUTH_CREDENTIALS,
    GOOGLE_OAUTH_CREDENTIALS_JSON,
)

log = logging.getLogger("assessor.calendar_mcp")

# Pacote npm do servidor MCP, com a versão FIXA: sem o "@2.8.1", o npx baixaria
# sempre a última versão, e uma mudança nos nomes/parâmetros das tools poderia
# quebrar a agenda sem ninguém ter mexido no código. Para atualizar, troque aqui
# e teste de novo.
PACOTE_MCP = "@cocal/google-calendar-mcp@2.8.1"

# Variáveis do sistema que o processo do npx precisa herdar. O SDK do MCP só repassa
# um punhado (PATH, HOME...); sem estas, o npx não consegue baixar o pacote em redes
# com proxy (empresa, faculdade, alguns servidores na nuvem).
VARIAVEIS_REDE = (
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "npm_config_https_proxy", "npm_config_proxy", "npm_config_noproxy",
    "XDG_CONFIG_HOME",
)

# Pasta onde os arquivos do "modo nuvem" (conteúdo colado nas variáveis *_JSON) são recriados.
PASTA_NUVEM = Path(tempfile.gettempdir()) / "assessor-gcal"

# O servidor expõe mais tools do que o agente precisa (contas, cores, convites...).
# Só estas chegam ao agente — o resto fica fora do alcance do modelo de propósito.
TOOLS_PERMITIDAS = {
    "get-current-time",
    "list-events",
    "search-events",
    "get-event",
    "get-freebusy",
    "create-event",
    "update-event",
    "delete-event",
}

TIMEOUT_CONEXAO_S = 120   # a 1ª subida baixa o pacote via npx; pode demorar
TIMEOUT_CHAMADA_S = 60


class CalendarIndisponivel(RuntimeError):
    """O servidor MCP do Google Calendar não pôde ser iniciado/conectado."""


def _gravar_json(conteudo: str, destino: Path, nome_variavel: str) -> Path:
    """Valida o JSON colado numa variável de ambiente e grava em arquivo."""
    try:
        dados = json.loads(conteudo)
    except json.JSONDecodeError as e:
        raise CalendarIndisponivel(
            f"{nome_variavel} não contém um JSON válido (cole o conteúdo do arquivo inteiro, numa linha só): {e}"
        ) from e
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(dados), encoding="utf-8")
    try:
        os.chmod(destino, 0o600)   # só o próprio usuário lê
    except OSError:
        pass
    return destino


def _caminho_token() -> str | None:
    """Onde o MCP guarda/lê o token de login. None = padrão do próprio MCP (pasta do usuário)."""
    if GOOGLE_CALENDAR_MCP_TOKEN_PATH:
        caminho = Path(GOOGLE_CALENDAR_MCP_TOKEN_PATH).expanduser()
        if not caminho.is_absolute():
            caminho = BASE_DIR / caminho
    elif GOOGLE_CALENDAR_MCP_TOKEN_JSON:
        caminho = PASTA_NUVEM / "tokens.json"
    else:
        return None

    # Modo nuvem: recria o arquivo de token a partir da variável. Só na PRIMEIRA vez:
    # depois disso o próprio MCP atualiza o arquivo quando renova o acesso.
    if GOOGLE_CALENDAR_MCP_TOKEN_JSON and not caminho.exists():
        _gravar_json(GOOGLE_CALENDAR_MCP_TOKEN_JSON, caminho, "GOOGLE_CALENDAR_MCP_TOKEN_JSON")
    return str(caminho)


def _caminho_credenciais() -> Path:
    if GOOGLE_OAUTH_CREDENTIALS_JSON:
        return _gravar_json(
            GOOGLE_OAUTH_CREDENTIALS_JSON, PASTA_NUVEM / "gcp-oauth.keys.json", "GOOGLE_OAUTH_CREDENTIALS_JSON"
        )
    if not GOOGLE_OAUTH_CREDENTIALS:
        raise CalendarIndisponivel(
            "GOOGLE_OAUTH_CREDENTIALS não está definido no .env "
            "(caminho do JSON de credenciais OAuth do Google)."
        )
    caminho = Path(GOOGLE_OAUTH_CREDENTIALS).expanduser()
    if not caminho.is_absolute():
        caminho = BASE_DIR / caminho
    if not caminho.exists():
        raise CalendarIndisponivel(f"Arquivo de credenciais do Google não encontrado: {caminho}")
    return caminho


def _explicar_erro(erro: BaseException | None) -> str:
    """Desembrulha erros do asyncio (ExceptionGroup) para mostrar a causa real.

    Sem isso, qualquer falha aparecia só como "unhandled errors in a TaskGroup",
    o que não diz nada (era assim que um npx sem internet, por exemplo, aparecia).
    """
    while isinstance(erro, BaseExceptionGroup) and erro.exceptions:
        erro = erro.exceptions[0]
    if erro is None:
        return "erro desconhecido"
    return f"{type(erro).__name__}: {erro}"


# Trechos que o servidor MCP devolve quando falta o login do Google ou ele venceu
# (em modo "Teste" no Google Cloud, o login vale só uns 7 dias).
_SINAIS_LOGIN = ("No valid Google account tokens", "invalid_grant", "No token file found")

MENSAGEM_LOGIN = (
    "ERRO: o Google Calendar não está conectado (login do Google ausente ou vencido). "
    "Nenhum evento foi lido, criado ou alterado. Para resolver, quem administra o "
    "Assessor precisa refazer o login com: npx @cocal/google-calendar-mcp auth"
)


def _traduzir_erro_login(texto: str) -> str:
    """Troca o erro técnico de login por um aviso claro (o agente repassa ao usuário)."""
    if any(sinal in texto for sinal in _SINAIS_LOGIN):
        return MENSAGEM_LOGIN
    return texto


def _como_texto(resultado: Any) -> str:
    """Normaliza o retorno da tool MCP (str ou lista de blocos) para texto puro."""
    if isinstance(resultado, str):
        return resultado
    if isinstance(resultado, list):
        partes = []
        for bloco in resultado:
            if isinstance(bloco, dict) and "text" in bloco:
                partes.append(str(bloco["text"]))
            elif isinstance(bloco, str):
                partes.append(bloco)
            else:
                partes.append(str(bloco))
        return "\n".join(partes)
    return str(resultado)


class _PonteCalendar:
    def __init__(self) -> None:
        self._trava = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._parar: asyncio.Event | None = None    # vive dentro do event loop da thread
        self._tools_async: dict[str, Any] = {}      # nome -> tool assíncrona do adapter
        self._tools_sync: list[StructuredTool] | None = None
        self._erro: BaseException | None = None

    # ------------------------------------------------------------------
    # Ciclo de vida da conexão
    # ------------------------------------------------------------------
    def carregar(self) -> list[StructuredTool]:
        """Garante a conexão e devolve as tools síncronas para o agente."""
        with self._trava:
            self._garantir()
            return list(self._tools_sync or [])

    def _garantir(self) -> None:
        with self._trava:
            if self._tools_sync is None:
                self._conectar()

    def _conectar(self) -> None:
        credenciais = _caminho_credenciais()
        env = {k: os.environ[k] for k in VARIAVEIS_REDE if os.environ.get(k)}
        env["GOOGLE_OAUTH_CREDENTIALS"] = str(credenciais)
        # Pede ao servidor só as tools que o agente usa: ele sobe mais leve.
        env["ENABLED_TOOLS"] = ",".join(sorted(TOOLS_PERMITIDAS))
        token = _caminho_token()
        if token:
            env["GOOGLE_CALENDAR_MCP_TOKEN_PATH"] = token

        npx = shutil.which("npx")
        if not npx:
            raise CalendarIndisponivel(
                "npx não encontrado no PATH. Instale o Node.js (versão LTS) e reabra o terminal."
            )

        config_servidor = {
            "gcal": {
                "transport": "stdio",
                "command": npx,
                "args": ["-y", PACOTE_MCP],
                "env": env,
            }
        }

        pronto = threading.Event()
        self._erro = None
        loop = asyncio.new_event_loop()
        self._loop = loop

        def alvo() -> None:
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(self._sessao(config_servidor, pronto))
            finally:
                pronto.set()
                loop.close()

        self._thread = threading.Thread(target=alvo, name="gcal-mcp", daemon=True)
        self._thread.start()

        if not pronto.wait(TIMEOUT_CONEXAO_S):
            self._derrubar()
            raise CalendarIndisponivel("Tempo esgotado ao iniciar o servidor MCP do Google Calendar.")
        if self._erro is not None or self._tools_sync is None:
            erro = self._erro
            self._derrubar()
            raise CalendarIndisponivel(
                f"Não foi possível conectar ao Google Calendar: {_explicar_erro(erro)}"
            ) from erro

    async def _sessao(self, config_servidor: dict, pronto: threading.Event) -> None:
        """Roda dentro da thread: abre a sessão MCP e a mantém viva até pedirem para parar."""
        try:
            # Import tardio: se o pacote não estiver instalado, só a agenda reclama
            # (o resto do Assessor.IA continua subindo normalmente).
            from langchain_mcp_adapters.client import MultiServerMCPClient
            from langchain_mcp_adapters.tools import load_mcp_tools

            cliente = MultiServerMCPClient(config_servidor)
            async with cliente.session("gcal") as sessao:
                todas = await load_mcp_tools(sessao)
                self._tools_async = {t.name: t for t in todas if t.name in TOOLS_PERMITIDAS}
                if not self._tools_async:
                    nomes = ", ".join(sorted(t.name for t in todas)) or "nenhuma"
                    raise RuntimeError(f"Nenhuma tool esperada do Calendar foi encontrada (recebi: {nomes}).")

                self._parar = asyncio.Event()
                self._tools_sync = [self._envolver(t) for t in self._tools_async.values()]
                log.info("Google Calendar MCP conectado: %s", ", ".join(sorted(self._tools_async)))
                pronto.set()
                await self._parar.wait()
        except BaseException as e:  # noqa: BLE001 — qualquer falha vira CalendarIndisponivel
            self._erro = e
            log.error("Falha na sessão do Google Calendar MCP: %s", _explicar_erro(e))
        finally:
            pronto.set()

    def _derrubar(self) -> None:
        """Pede para a sessão atual encerrar (fecha também o processo do npx)."""
        with self._trava:
            self._tools_sync = None
            loop, parar, thread = self._loop, self._parar, self._thread
            self._parar = None
            if loop is not None and parar is not None and not loop.is_closed():
                loop.call_soon_threadsafe(parar.set)
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=5)

    def fechar(self) -> None:
        self._derrubar()

    # ------------------------------------------------------------------
    # Tools síncronas
    # ------------------------------------------------------------------
    def _envolver(self, tool_async: Any) -> StructuredTool:
        nome = tool_async.name

        def _executar(**kwargs: Any) -> str:
            return self.chamar(nome, kwargs)

        return StructuredTool(
            name=nome,
            description=tool_async.description,
            args_schema=tool_async.args_schema,   # schema JSON vindo do próprio servidor MCP
            func=_executar,
        )

    def chamar(self, nome: str, argumentos: dict) -> str:
        """Executa uma tool do Calendar de forma síncrona. Nunca levanta: devolve texto."""
        try:
            with self._trava:
                self._garantir()
                tool = self._tools_async[nome]
                loop = self._loop
            futuro = asyncio.run_coroutine_threadsafe(tool.ainvoke(argumentos), loop)
            return _traduzir_erro_login(_como_texto(futuro.result(timeout=TIMEOUT_CHAMADA_S)))
        except CalendarIndisponivel as e:
            return f"ERRO: Google Calendar indisponível. {e}"
        except FuturoTimeout:
            return "ERRO: o Google Calendar demorou demais para responder."
        except ToolException as e:
            # Erro "de negócio" da tool (ex.: evento não encontrado, argumento inválido).
            return _traduzir_erro_login(f"ERRO da tool {nome}: {e}")
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "McpError":
                # Erro de protocolo do servidor (ex.: ainda não autenticado, -32600).
                return f"ERRO do servidor Google Calendar: {e}"
            # Qualquer outra coisa sugere conexão caída: derruba para reconectar na próxima.
            log.exception("Falha ao chamar %s; a conexão será refeita na próxima chamada.", nome)
            self._derrubar()
            return f"ERRO ao acessar o Google Calendar: {e}"


_ponte = _PonteCalendar()
atexit.register(_ponte.fechar)


def carregar_tools_calendar() -> list[StructuredTool]:
    """Tools do Google Calendar prontas para o agente de agenda (levanta CalendarIndisponivel)."""
    return _ponte.carregar()
