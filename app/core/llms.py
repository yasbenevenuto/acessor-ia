import os
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq

from dotenv import load_dotenv
load_dotenv()

# ==============================================================================
# MODELOS
# ==============================================================================
# Gemini 3.5 Flash-Lite: o mais rápido e barato da linha Gemini, com chamada
# de ferramentas (agenda e financeiro precisam disso). No plano gratuito ele
# aceita bem mais pedidos por dia que o 2.5 Flash, que o Google aposentou e
# desde 01/12/2026 já responde com este mesmo modelo por baixo dos panos.
# Os Gemini 3.x não aceitam temperature/top_p: o Google fixou esses valores.
# thinking_level="low" = pensa pouco antes de responder -> mais rápido e gasta
# menos tokens, mas ainda raciocina o bastante para escolher a tool certa.
llm_gemini = ChatGoogleGenerativeAI(
    model="gemini-3.5-flash-lite",
    thinking_level="low",
    api_key=os.getenv("GEMINI_API_KEY"),
)

llm_groq_pesado = ChatGroq(
    model="openai/gpt-oss-120b",
    temperature=0.7,
    api_key=os.getenv("GROQ_API_KEY"),
    reasoning_format="parsed",  # separa o raciocínio em additional_kwargs['reasoning_content']
)

llm_rapido = ChatGroq(
    model="qwen/qwen3.8-27b",
    temperature=0.0,
    api_key=os.getenv("GROQ_API_KEY"),
    reasoning_format="parsed",
    reasoning_effort="none",  
    max_tokens=1000,         
)

# Gemini com fallback para Groq pesado
llm_especialista = llm_gemini.with_fallbacks([llm_groq_pesado])