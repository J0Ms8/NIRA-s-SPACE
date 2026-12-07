import os
import sqlite3
import uuid
import json
import time
import re
from datetime import datetime
from typing import List, Optional, Dict, Any, AsyncGenerator
import asyncio
import aiohttp
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
import chromadb
from chromadb.config import Settings
from sentence_transformers import CrossEncoder, SentenceTransformer
import torch 

# Importamos del nuevo config
from config import (
    USE_VLLM,
    VLLM_API_URL,
    VLLM_MODEL_NAME,
    GGUF_PATH,
    EMBEDDING_MODEL,
    DATABASE_PATH,
    CHROMA_DB_PATH,
    MODELS_DIR,
    DATA_DIR,
    LOGS_PATH
)
os.makedirs(DATA_DIR, exist_ok=True)

app = FastAPI(title="Tomibot Chatbot API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], 
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

device = 'cuda' if torch.cuda.is_available() else 'cpu'
print(f"🚀 Dispositivo de Inferencia Detectado: {device.upper()}")
if device == 'cuda':
    print(f"   GPU: {torch.cuda.get_device_name(0)}")

# 1. Carga de Embeddings Local (SentenceTransformers)
print("Cargando modelo de embeddings local...")
embedding_model_local = SentenceTransformer(EMBEDDING_MODEL, device=device)

# 2. Carga de Cross-Encoder
print("Cargando modelo Cross-Encoder (Multilingüe)...")
MODEL_PATH = os.path.join(MODELS_DIR, 'cross_encoder_mmarco')

if os.path.exists(MODEL_PATH):
    print(f"Cargando desde local: {MODEL_PATH}")
    cross_encoder = CrossEncoder(MODEL_PATH, device=device)
else:
    print("Modelo local no encontrado. Descargando de Hugging Face (requiere internet)...")
    cross_encoder = CrossEncoder('cross-encoder/mmarco-mMiniLMv2-L12-H384-v1', device=device)

# 3. Carga de LLM (Llama-cpp o vLLM)
llm = None
if not USE_VLLM:
    print("Inicializando llama-cpp-python...")
    from llama_cpp import Llama
    if os.path.exists(GGUF_PATH):
        try:
            llm = Llama(
                model_path=GGUF_PATH,
                n_gpu_layers=-1, 
                n_ctx=4096,
                verbose=False
            )
            print("✅ LLM GGUF listo en GPU.")
        except Exception as e:
            print(f"❌ Error al cargar modelo GGUF: {e}")
    else:
        print(f"❌ Archivo GGUF no encontrado en {GGUF_PATH}")
else:
    print(f"✅ Usando servidor vLLM remoto en {VLLM_API_URL}.")

@app.on_event("startup")
async def startup_event():
    pass

# Configuración de Base de Datos
def init_db():
    conn = sqlite3.connect(DATABASE_PATH)
    conn.execute('PRAGMA journal_mode=WAL;')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            title TEXT,
            created_at TIMESTAMP,
            updated_at TIMESTAMP
        );
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT,
            role TEXT,
            content TEXT,
            timestamp TIMESTAMP,
            FOREIGN KEY (conversation_id) REFERENCES conversations (id)
        );
    ''')
    conn.commit()
    conn.close()

init_db()

# Configuración de ChromaDB
chroma_client = chromadb.PersistentClient(
    path=CHROMA_DB_PATH,
    settings=Settings(anonymized_telemetry=False)
)
tramites_collection = chroma_client.get_or_create_collection(name="documents")
turismo_collection = chroma_client.get_or_create_collection(name="turismo")

class ChatRequest(BaseModel):
    message: str
    conversation_id: Optional[str] = None

def get_db_connection():
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def save_message(conversation_id: str, role: str, content: str):
    conn = get_db_connection()
    try:
        msg_id = str(uuid.uuid4())
        timestamp = datetime.now().isoformat()
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, timestamp) VALUES (?, ?, ?, ?, ?)",
            (msg_id, conversation_id, role, content, timestamp)
        )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (timestamp, conversation_id)
        )
        conn.commit()
    finally:
        conn.close()

def create_conversation() -> str:
    conn = get_db_connection()
    try:
        conv_id = str(uuid.uuid4())
        timestamp = datetime.now().isoformat()
        title = f"Conversación {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, title, timestamp, timestamp)
        )
        conn.commit()
        return conv_id
    finally:
        conn.close()

def get_history(conversation_id: str, limit: int = 6) -> List[Dict]:
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY timestamp ASC",
            (conversation_id,)
        )
        rows = cursor.fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in rows[-limit:]]
    finally:
        conn.close()

async def get_embedding(text: str) -> Optional[List[float]]:
    try:
        def _get():
            return embedding_model_local.encode(text).tolist()
        return await asyncio.to_thread(_get)
    except Exception as e:
        print(f"Error obteniendo embedding: {e}")
    return None

import pandas as pd
from config import CSV_PATH, TURISMO_CSV_PATH

print("Cargando dominios de conocimiento...")
try:
    df_tramites = pd.read_csv(CSV_PATH)
    valid_tramites = df_tramites['nombre_tramite'].dropna().unique().tolist()
    
    df_turismo = pd.read_csv(TURISMO_CSV_PATH)
    valid_turismo = df_turismo['nombre_lugar'].dropna().unique().tolist()
    
    VALID_TOPICS = valid_tramites + valid_turismo
    print(f"Dominio cargado: {len(VALID_TOPICS)} tópicos válidos.")
except Exception as e:
    print(f"Advertencia: No se pudieron cargar los tópicos válidos: {e}")
    VALID_TOPICS = []

# --- Wrapper Universal para Inferencia LLM ---
async def run_llm(prompt: str, max_new_tokens: int = 128) -> str:
    if USE_VLLM:
        async with aiohttp.ClientSession() as session:
            payload = {
                "model": VLLM_MODEL_NAME,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_new_tokens,
                "temperature": 0.1,
                "stream": False
            }
            try:
                async with session.post(f"{VLLM_API_URL}/chat/completions", json=payload) as response:
                    if response.status == 200:
                        data = await response.json()
                        return data["choices"][0]["message"]["content"]
            except Exception as e:
                print(f"vLLM Error: {e}")
            return ""
    else:
        if not llm: return ""
        def _generate():
            resp = llm.create_chat_completion(
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_new_tokens,
                temperature=0.1
            )
            return resp["choices"][0]["message"]["content"]
        return await asyncio.to_thread(_generate)

async def rewrite_query(user_query: str, history: List[Dict]) -> str:
    history_context = ""
    if history:
         history_context = "\n".join([f"{msg['role']}: {msg['content']}" for msg in history[-4:]])

    prompt = f"""
    Eres un experto en gestión de diálogo y recuperación de información. Tu trabajo es reescribir la última pregunta del usuario basándote en el historial, PERO con una estricta detección de cambio de tema.

    TUS INSTRUCCIONES:
    ANALIZA: Compara la "Pregunta Actual" con el "Historial Resumido".
    
    DECIDE:
    Caso A (Continuación): Si la pregunta es "y cuánto cuesta", "dónde es", "qué necesito", o se refiere claramente al tema anterior -> FUSIONA (Ej: "Costo de [tema anterior]").
    Caso B (Cambio de Tema): Si la pregunta introduce un sustantivo nuevo totalmente ajeno (ej: veníamos de Licencia y ahora pregunta por "CURP", "Turismo", "Acta de Nacimiento") -> IGNORA EL HISTORIAL. Reescribe la pregunta como si fuera la primera vez.

    EJEMPLOS DE COMPORTAMIENTO:
    Historial: "Licencia de conducir". Input: "¿Dónde saco la cita?" -> Output: "¿Dónde sacar cita para licencia de conducir?" (Fusión).
    Historial: "Licencia de conducir". Input: "¿Y para el pasaporte?" -> Output: "Requisitos para trámite de pasaporte" (Cambio de tema detectado, ignora licencia).
    Historial: "Licencia de conducir". Input: "Recomienda lugares para comer" -> Output: "Recomendaciones de restaurantes y turismo" (Cambio drástico, ignora licencia).

    SALIDA: Devuelve SOLO la pregunta reescrita, sin explicaciones.
    
    INPUT:
    ---
    Historial Resumido:
    {history_context}
    ---
    Pregunta Actual: "{user_query}"
    """
    
    try:
        res = await run_llm(prompt, max_new_tokens=64)
        if res:
            return res.strip().strip('"')
    except Exception as e:
        print(f"Error en rewrite_query: {e}")
    return user_query

async def contextualize_query(message: str, history: List[Dict]) -> str:
    plan_keywords = ['plan', 'recorrido', 'itinerario', 'ruta', 'tarde', 'dia', 'día', 'visitar hoy']
    is_plan_request = any(kw in message.lower() for kw in plan_keywords)
    
    if is_plan_request:
        hint = "en la zona mencionada o las más populares"
        prompt_override = f"""
        El usuario está pidiendo un PLAN o ITINERARIO: "{message}".
        Tu tarea es convertir esto en una búsqueda de LUGARES TURÍSTICOS para armar ese plan.
        NO busques "cómo hacer un plan". BUSCA: "Lugares turísticos recomendados {hint} para visitar".
        
        Salida esperada (ejemplo): "Lugares turísticos en Centro Histórico para recorrido de una tarde"
        """
        try:
            res = await run_llm(prompt_override, max_new_tokens=64)
            if res:
                return res.strip()
        except:
             pass 

    if not history:
        return message
        
    history_str = "\n".join([f"{msg['role']}: {msg['content']}" for msg in history[-4:]])
    topics_str = "\n".join([f"- {t}" for t in VALID_TOPICS[:200]]) 
    
    prompt = f"""
    Historial de conversación:
    {history_str}
    
    Usuario (Mensaje actual): {message}
    
    LISTA OFICIAL DE TEMAS QUE CONOCES (DOMINIO):
    {topics_str}
    
    TU TAREA: Reescribir la pregunta del usuario para que sea clara y autónoma.
    
    REGLAS DE ORO:
    1. **MAPEO AL DOMINIO:** Si el usuario usa un término específico (ej: "cuenta", "licencia", "cita"), DEBES completarlo usando EXACTAMENTE uno de los temas de la LISTA OFICIAL anterior. 
       - Si dice "abrir cuenta" y en la lista está "Unificación de Cuentas AFORE", usa ese. NO inventes "cuenta bancaria".
    2. **EXCEPCIÓN PARA EXPLORACIÓN:** Si el usuario hace una pregunta ABIERTA o en PLURAL (ej: "¿Qué lugares visitar?", "¿Qué trámites hay?"), **NO** fuerces un solo tema. Mantén la pregunta abierta para buscar coincidencias generales.
    3. **ANALIZA EL CONTEXTO:** ¿El usuario sigue hablando del Mismo TEMA que en el historial?
    4. **SI CAMBIA DE TEMA:** (Ej: Hablaba de licencias y ahora dice "Me robaron"), IGNORA EL HISTORIAL.
    
    SALIDA: Únicamente la pregunta reescrita.
    """
    
    try:
        res = await run_llm(prompt, max_new_tokens=64)
        if res:
            return res.strip()
    except Exception as e:
        print(f"Error contextualizando: {e}")
    
    return message

async def classify_intent(message: str) -> str:
    prompt = f"""
    Eres un clasificador de intenciones experto. Tu trabajo es enrutar la consulta del usuario a la base de datos correcta.
    
    Mensaje: "{message}"
    
    CATEGORIAS:
    1. **EJECUTAR_TRAMITE**: Si el usuario dice explícitamente que quiere "pagar", "generar ficha", "línea de captura", o realizar el pago de un trámite.
    2. **TRAMITE**: Si el usuario pregunta sobre documentos oficiales, licencias, actas, impuestos, robos, denuncias, requisitos, costos de gobierno.
    3. **TURISMO**: Si el usuario pregunta qué hacer, lugares para visitar, comida, museos, parques, "dónde ir en Puebla", "lugares bonitos", planes, itinerarios.
    4. **GENERAL**: Saludos ("hola"), despedidas, agradecimientos ("gracias"), o charla social sin intención de búsqueda específica.
    
    Responde SOLO con una de las palabras: EJECUTAR_TRAMITE, TRAMITE, TURISMO, GENERAL.
    """
    
    try:
        res = await run_llm(prompt, max_new_tokens=16)
        if res:
            intent = res.strip().upper()
            if "EJECUTAR_TRAMITE" in intent: return "EJECUTAR_TRAMITE"
            if "TRAMITE" in intent: return "TRAMITE"
            if "TURISMO" in intent: return "TURISMO"
    except Exception as e:
        print(f"Error clasificando intent: {e}")
    return "GENERAL" 

async def extract_payment_entities(message: str, history_str: str) -> dict:
    prompt = f"""
    Eres un extractor de entidades. Extrae la información de pago del usuario a partir del historial y el mensaje actual.
    
    Historial:
    {history_str}
    
    Mensaje actual: "{message}"
    
    Extrae la siguiente información en formato JSON estricto:
    1. "tramite": El nombre del trámite que quiere pagar (ej. "Acta de Nacimiento", "Tenencia", "Control Vehicular"). Si no sabes, pon null.
    2. "curp": Si el usuario menciona un CURP (18 caracteres). Si no, pon null.
    3. "placa": Si menciona un número de placa de auto. Si no, pon null.
    4. "rfc": Si menciona su RFC. Si no, pon null.
    5. "cuenta_predial": Si menciona su cuenta predial. Si no, pon null.
    
    Responde ÚNICAMENTE con un JSON válido usando estas 5 claves, sin texto adicional.
    """
    try:
        result = await run_llm(prompt, max_new_tokens=128)
        import re
        json_match = re.search(r'\{.*\}', result, re.DOTALL)
        if json_match:
            import json
            return json.loads(json_match.group(0))
    except Exception as e:
        print(f"Error extrayendo entidades: {e}")
    return {"tramite": None, "curp": None, "placa": None, "rfc": None, "cuenta_predial": None}

def _log_interaction_sync(u_query, rw_query, intent_detected, resp_text, score_val):
    try:
        filename = LOGS_PATH
        if not os.path.exists(filename):
            with open(filename, "w", encoding="utf-8") as f:
                f.write("timestamp|user_query|rewritten_query|intent|response_preview|best_score\n")
        
        with open(filename, "a", encoding="utf-8") as f:
            ts = datetime.now().isoformat()
            clean_resp = resp_text.replace("\n", " ")[:100] + "..." 
            f.write(f"{ts}|{u_query}|{rw_query}|{intent_detected}|{clean_resp}|{score_val}\n")
    except Exception as e:
        print(f"Error logging interaction: {e}")

async def log_interaction(u_query, rw_query, intent_detected, resp_text, score_val):
    await asyncio.to_thread(_log_interaction_sync, u_query, rw_query, intent_detected, resp_text, score_val)

async def generate_response_stream(message: str, conversation_id: str) -> AsyncGenerator[str, None]:
    banned_words = {
        'política', 'partido', 'elecciones', 'fraude', 'voto', 'candidato', 
        'idiota', 'estúpido', 'mierda', 'puto', 'pendejo', 'chinga', 'cabrón', 'verga'
    }
    msg_lower = message.lower()
    if any(word in msg_lower for word in banned_words):
        yield "Como Asistente de Gobierno, mi misión es apoyar exclusivamente en Trámites y Turismo del Estado. Por favor, reformula tu pregunta."
        return

    history = get_history(conversation_id, limit=6)
    history_text = "\n".join([f"{'Usuario' if msg['role'] == 'user' else 'Asistente'}: {msg['content']}" for msg in history])
    
    optimized_query = await rewrite_query(message, history)
    print(f"Original: {message} -> Rewritten: {optimized_query}")

    asyncio.create_task(log_interaction(message, optimized_query, "PENDING", "", 0.0))
    
    intent_task = classify_intent(optimized_query)
    context_task = contextualize_query(optimized_query, history)
    
    intent, search_query = await asyncio.gather(intent_task, context_task)
    
    print(f"--> Decisión del Router: {intent}")
    
    search_collection = None
    system_prompt = ""
    context_text = ""
    best_score_found = 0.0

    if intent == "EJECUTAR_TRAMITE":
        entities = await extract_payment_entities(message, history_text)
        tramite = entities.get("tramite")
        
        if not tramite:
             resp = "Para poder generar tu ficha de pago, por favor indícame **qué trámite** deseas pagar (ej. Acta de Nacimiento, Control Vehicular, Licencia de Conducir)."
             yield resp
             asyncio.create_task(log_interaction(message, optimized_query, intent, resp, 0.0))
             return
             
        tramite_lower = str(tramite).lower()
        requisito = "CURP"
        dato_extraido = entities.get("curp")
        
        if "acta" in tramite_lower or "nacimiento" in tramite_lower:
            requisito = "CURP"
            dato_extraido = entities.get("curp")
        elif "vehicular" in tramite_lower or "tenencia" in tramite_lower or "placa" in tramite_lower:
            requisito = "Placa"
            dato_extraido = entities.get("placa")
        elif "licencia" in tramite_lower or "conducir" in tramite_lower:
            requisito = "RFC"
            dato_extraido = entities.get("rfc")
        elif "predial" in tramite_lower:
            requisito = "Cuenta Predial"
            dato_extraido = entities.get("cuenta_predial")
            
        if not dato_extraido:
             resp = f"Para generar tu ficha de pago para **{tramite}**, necesito que me proporciones tu **{requisito}**."
             yield resp
             asyncio.create_task(log_interaction(message, optimized_query, intent, resp, 0.0))
             return
             
        import random
        import string
        ref = "REF-GOB-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
        
        resp = f"✅ **Ficha de pago generada exitosamente.**\n\n**Trámite**: {tramite}\n**{requisito}**: {dato_extraido}\n**Referencia de Pago**: `{ref}`\n\nPuedes presentar esta referencia en ventanilla bancaria, OXXO, o pagar directamente en el portal en línea del Gobierno del Estado."
        yield resp
        asyncio.create_task(log_interaction(message, optimized_query, intent, resp, 1.0))
        return

    elif intent == "GENERAL":
        system_prompt = f"""
        Eres Tomi, un asistente digital amable y leal del Gobierno de Puebla, listo para ayudar con trámites o recomendaciones turísticas.
        REGLAS: Responde de forma cordial. Si es un saludo, preséntate. NO inventes información.
        HISTORIAL: {history_text}
        USUARIO: {message}
        RESPUESTA:
        """
        context_text = "N/A"

    else:
        top_k_final = 3
        if intent == "TRAMITE":
            search_collection = tramites_collection
            role_description = "Eres Tomi, el Asistente Virtual Oficial del Gobierno de Puebla. Tu personalidad es servicial, precisa y eficiente."
            mission = "Tu misión es facilitar la vida del ciudadano guiándolo paso a paso. No uses emojis excesivos, sé claro y formal."
        elif intent == "TURISMO":
            search_collection = turismo_collection
            role_description = "Eres Tomi, un experto guía turístico de Puebla. Tu personalidad es alegre, cálida y entusiasta."
            mission = "Te encanta recomendar lugares, comida y experiencias. Integra emojis (🌮, ⛪, 🌟) naturalmente."
            top_k_final = 5
        
        novelty_keywords = ['otro', 'más', 'mas', 'diferente', 'distinto', 'además', 'cuales', 'opciones']
        novelty_mode = any(kw in optimized_query.lower() for kw in novelty_keywords)
        
        zone_filter = None
        match = re.search(r"\[ZONA:\s*(.*?)\]", search_query, re.IGNORECASE)
        if match:
             zone_name = match.group(1).strip().lower()
             zone_filter = {"zona": {"$in": [zone_name, zone_name.capitalize(), zone_name.title()]}}
             search_query = re.sub(r"\[ZONA:\s*.*?\]", "", search_query).strip()

        query_embedding = await get_embedding(search_query)
        
        if query_embedding and search_collection:
            initial_k = 20 if novelty_mode else 15
            
            query_kwargs = {
                "query_embeddings": [query_embedding],
                "n_results": initial_k
            }
            if zone_filter and intent == "TURISMO":
                 query_kwargs["where"] = {"zona": match.group(1).strip().title()}
            
            results = await asyncio.to_thread(
                search_collection.query,
                **query_kwargs
            )
            
            candidates = []
            seen_titles = set()

            if results and results['metadatas']:
                metadatas = results['metadatas'][0]
                for meta in metadatas:
                    title = meta.get('nombre_tramite') or meta.get('nombre_lugar')
                    if title and title in seen_titles: continue
                    if title:
                         if novelty_mode and title.lower() in history_text.lower():
                             continue
                         seen_titles.add(title)

                    doc_text = f"{meta.get('nombre_tramite', '')} {meta.get('nombre_lugar', '')} {meta.get('descripcion', '')} {meta.get('zona', '')}"
                    candidates.append({"meta": meta, "text": doc_text})

            if candidates:
                pairs = [[search_query, c["text"]] for c in candidates]
                scores = await asyncio.to_thread(cross_encoder.predict, pairs)
                
                scored_candidates = []
                for i, score in enumerate(scores):
                    scored_candidates.append({"meta": candidates[i]["meta"], "score": score})
                
                scored_candidates.sort(key=lambda x: x["score"], reverse=True)
                
                best_score = scored_candidates[0]["score"]
                best_score_found = float(best_score)
                
                if best_score < -4:
                    context_text = "NO_RELEVANT_DATA_FOUND"
                else:
                    final_results = scored_candidates[:top_k_final]
                    for item in final_results:
                        meta = item["meta"]
                        ignored_keys = ["id_unico", "id", "created_at", "updated_at", "hnsw:space"] 
                        source_name = meta.get('nombre_tramite') or meta.get('nombre_lugar') or "Fuente Desconocida"
                        dump_lines = []
                        for k, v in meta.items():
                            if k.lower() not in ignored_keys:
                                val_str = str(v)
                                if k.lower() == 'descripcion':
                                    words = val_str.split()
                                    if len(words) > 50:
                                        val_str = " ".join(words[:50]) + "..."
                                dump_lines.append(f"{k.upper()}: {val_str}")
                                
                        dump = "\n".join(dump_lines)
                        context_text += f"\n---\nFUENTE OFICIAL: {source_name}\n{dump}\n---"
            else:
                 context_text = "No se encontraron resultados relevantes."
        else:
             context_text = "Error en búsqueda."

        instructions_extra = ""
        if intent == "TURISMO":
            instructions_extra = """
            INSTRUCCIÓN ESPECIAL PLANES/ITINERARIOS (FEW-SHOT):
            Si el usuario pide un PLAN, RECORRIDO o ITINERARIO, DEBES responder EXACTAMENTE con este formato visual:
            
            1. Agrupa por ZONA.
            2. Suma los tiempos estimados (TIEMPO_RECORRIDO).
            
            FORMATO ESPERADO (Respeta los emojis y viñetas):
            
            ¡Claro! Aquí tienes un plan ideal en la zona de **[Zona]**:
            
            - 🕐 **10:00 AM** | 📍 **[Nombre del Lugar 1]**
              *Tiempo sugerido: 2 horas*
              📝 [Breve descripción de qué hacer]
              
            - 🕐 **12:30 PM** | 📍 **[Nombre del Lugar 2]**
              *Tiempo sugerido: 1.5 horas*
              📝 [Breve descripción]
            """
            
        system_prompt = f"""
        {role_description}
        {mission}
        
        {instructions_extra}
        
        INSTRUCCIONES PRINCIPALES:
        1. Utiliza ÚNICAMENTE la información provista en la sección CONTEXTO DE BÚSQUEDA.
        2. Si el contexto dice "NO_RELEVANT_DATA_FOUND" o no contiene la respuesta, di claramente "No tengo información oficial sobre esto en mi base de datos". NO inventes respuestas.
        3. Resume la información de forma amigable.
        
        CONTEXTO DE BÚSQUEDA:
        {context_text}
        
        HISTORIAL DE CONVERSACIÓN:
        {history_text}
        
        PREGUNTA DEL USUARIO:
        {message}
        """

    # --- GENERACIÓN FINAL (STREAMING) ---
    full_response = ""
    
    if USE_VLLM:
        payload = {
            "model": VLLM_MODEL_NAME,
            "messages": [
                {"role": "system", "content": "Eres Tomi, asistente del Gobierno de Puebla."},
                {"role": "user", "content": system_prompt}
            ],
            "temperature": 0.3,
            "stream": True
        }
        async with aiohttp.ClientSession() as session:
            try:
                async with session.post(f"{VLLM_API_URL}/chat/completions", json=payload) as response:
                    async for line in response.content:
                        if line:
                            decoded = line.decode('utf-8').strip()
                            if decoded.startswith("data: "):
                                data_str = decoded[6:]
                                if data_str == "[DONE]": break
                                try:
                                    chunk = json.loads(data_str)
                                    delta = chunk["choices"][0].get("delta", {})
                                    if "content" in delta:
                                        content = delta["content"]
                                        full_response += content
                                        yield content
                                except: pass
            except Exception as e:
                yield f"Error de conexión con vLLM: {e}"
    else:
        if not llm:
            yield "Error: LLM local no está inicializado."
            return
            
        def _stream_generator():
            return llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": "Eres Tomi, asistente del Gobierno de Puebla."},
                    {"role": "user", "content": system_prompt}
                ],
                temperature=0.3,
                stream=True
            )
        try:
            stream = await asyncio.to_thread(_stream_generator)
            for chunk in stream:
                delta = chunk["choices"][0].get("delta", {})
                if "content" in delta:
                    content = delta["content"]
                    full_response += content
                    yield content
                    await asyncio.sleep(0)
        except Exception as e:
            yield f"Error generando respuesta local: {e}"

    # Log async final
    asyncio.create_task(log_interaction(message, optimized_query, intent, full_response, best_score_found))

# Endpoints
@app.post("/chat")
async def chat_endpoint(request: ChatRequest):
    conv_id = request.conversation_id
    if not conv_id:
        conv_id = create_conversation()
    
    save_message(conv_id, "user", request.message)
    
    async def response_generator():
        full_response = ""
        async for chunk in generate_response_stream(request.message, conv_id):
            full_response += chunk
            yield chunk
            
        save_message(conv_id, "assistant", full_response)

    return StreamingResponse(response_generator(), media_type="text/plain")

@app.get("/conversations")
def get_conversations():
    conn = get_db_connection()
    try:
        cursor = conn.execute("SELECT id, title, created_at, updated_at FROM conversations ORDER BY updated_at DESC")
        rows = cursor.fetchall()
        return [{"id": row["id"], "title": row["title"], "created_at": row["created_at"], "updated_at": row["updated_at"]} for row in rows]
    finally:
        conn.close()

@app.get("/conversations/{conversation_id}/history")
def get_conversation_history(conversation_id: str):
    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "SELECT role, content, timestamp FROM messages WHERE conversation_id = ? ORDER BY timestamp ASC",
            (conversation_id,)
        )
        rows = cursor.fetchall()
        return [{"role": row["role"], "content": row["content"], "timestamp": row["timestamp"]} for row in rows]
    finally:
        conn.close()