# UniResearchAI · Práctica 3

## Consultar archivos desde el chat

Inicia sesión, abre una conversación y selecciona **Adjuntar archivo**. Admite PDF, DOCX, XLSX, PPTX, TXT, MD, CSV, TSV, JSON y LOG. Cuando aparezca el nombre del archivo, escribe una pregunta concreta. La búsqueda recupera fragmentos privados de esa conversación. Las citas identifican el archivo y la unidad extraída. El modelo recibe los fragmentos recuperados. Se admiten cinco archivos por conversación y hasta 8 MB por archivo. Los archivos de texto deben usar UTF-8. Para PDF escaneados, aplica OCR primero. El procesamiento se centra en el texto y los valores guardados de las hojas, sin interpretación visual ni recálculo de fórmulas.

## Conectar a Supabase

Para activar **Supabase Auth**, configura `AUTH_PROVIDER=supabase`, `SUPABASE_URL` y `SUPABASE_PUBLISHABLE_KEY` en el servicio de Render. Habilita el proveedor Email en Supabase Auth y configura Site URL como la URL pública de UniResearchAI. El formulario cambia de nombre de usuario a correo electrónico. Si está habilitada la confirmación de correo, cada usuario confirma su dirección antes de iniciar sesión. Se usa el UUID validado por Supabase como propietario de las conversaciones. La cuenta local anterior y sus conversaciones requieren una asociación explícita para migrar. Las contraseñas locales no se reutilizan en Supabase. PostgreSQL de Render puede seguir almacenando los chats.

El despliegue original usa PostgreSQL de Render. Para usar un proyecto de Supabase, copia la cadena de conexión PostgreSQL del panel **Connect** y configura `DATABASE_URL` como secreto del servidor. Usa la conexión directa si tu hosting tiene IPv6. Si necesita IPv4, usa **Session pooler**, puerto 5432. Activa TLS y comprueba que el rol puede instalar o usar `cube` y crear el esquema `uniresearch_practica3`. La aplicación usa autenticación propia y guarda los fragmentos en PostgreSQL.

Si ya existe una instalación, cambiar `DATABASE_URL` a una base vacía inicia una instalación nueva. Para conservar usuarios, documentos e historial, primero respalda y restaura el esquema en la base de destino y prueba el acceso antes de cambiar la conexión pública. En un Blueprint de Render, sustituye la referencia `fromDatabase` de `DATABASE_URL` por una variable secreta para poder gestionar la conexión externa.

Asistente en español de la biblioteca ficticia del aula. Busca en documentos propios, consulta la temperatura actual de ciudades ecuatorianas y guarda conversaciones privadas. La carpeta de esta práctica puede incorporarse bajo `UniResearchAI/Practica3_LangChain`.

## Arquitectura

```mermaid
flowchart TD
    Browser["Chat web propio"] --> API["FastAPI"]
    API --> Auth["Usuarios y sesiones de acceso"]
    API --> Agent["LangChain create_agent"]
    Agent --> Model["Cerebras"]
    Agent --> Memory["PostgresSaver"]
    Agent --> RAG["buscar_biblioteca"]
    Agent --> Weather["clima"]
    RAG --> PG["PostgreSQL con cube y GiST"]
    Memory --> PG
    Auth --> PG
    Weather --> Meteo["Open-Meteo"]
```

- **Agente.** El prompt de `agent.py` define el papel educativo, el manejo de pasajes recuperados, la obligación de citar y cuándo usar cada herramienta. LangChain selecciona la herramienta durante cada turno.
- **RAG.** `knowledge/` contiene tres documentos propios, ficticios y aptos para mostrar al docente. La ingesta acepta PDF con texto, TXT y Markdown. Conserva archivo, página y fragmento. Para TXT y Markdown la página lógica es 1. La interfaz deja desplegar los pasajes y presenta las citas en texto.
- **Memoria.** El UUID de cada conversación es el `thread_id`. `PostgresSaver` conserva mensajes y resultados de herramientas en PostgreSQL. El servidor exige sesión autenticada y comprueba el propietario antes de leer o actualizar el hilo. Un bloqueo y una transacción serializan los turnos de un mismo hilo.
- **Usuarios.** El registro usa un nombre de usuario y una contraseña con hash scrypt y sal individual. El token de sesión es aleatorio, su resumen se conserva en PostgreSQL y se revoca al cerrar sesión. La cookie es HttpOnly, SameSite=Strict y Secure en la nube. Los POST verifican el origen y los intentos de acceso están limitados. Para esta práctica, la política es un máximo de 24 preguntas por conversación.
- **Herramienta externa.** `clima` consulta Open-Meteo con coordenadas públicas de ciudades autorizadas. Envía exclusivamente coordenadas públicas y parámetros meteorológicos. Los resultados muestran hora local y temperatura estimada.

## Fragmentación y búsqueda

Se usa `RecursiveCharacterTextSplitter` con **550 caracteres** y **80 de solapamiento**. El tamaño mantiene cerca un subtítulo y sus oraciones en documentos breves. Los 80 caracteres, cerca del 15 % del tamaño máximo, reducen la pérdida de contexto entre cortes. Se conserva el límite de página y el solapamiento real depende de los separadores elegidos.

La función de embedding codifica palabras y trigramas de caracteres en **96 dimensiones** mediante hashing con signo y normalización L2. Es un embedding léxico calculado en el servidor para el corpus breve de la práctica. Maneja acentos, variantes ortográficas y coincidencias parciales. Su cobertura de sinónimos es limitada. PostgreSQL almacena cada vector con la extensión `cube`, aplica un índice **GiST** y ordena por distancia euclidiana con `<->`. Para vectores unitarios, ese orden coincide con el de similitud coseno. La herramienta devuelve hasta cuatro pasajes con distancia de hasta 1,28. Ese umbral fue elegido para este corpus de demostración. Una huella de archivo y configuración hace que la ingesta sea idempotente.

## Ejecutar en local

1. Instala Python 3.12 y PostgreSQL 17 con la extensión `cube` (incluida en el instalador estándar y disponible como extensión de Render Postgres).
2. Crea una base y un usuario exclusivos para la práctica. Instala `cube` con `CREATE EXTENSION IF NOT EXISTS cube;` si tu cuenta de aplicación carece de ese permiso. Concede a la cuenta de la aplicación permisos sobre su propio esquema.
3. Crea un entorno virtual y configura el archivo de variables. En PowerShell:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   Copy-Item .env.example .env
   ```

4. Completa `.env` con las variables de la tabla. Para HTTP local configura `COOKIE_SECURE=false`. En Linux, el intérprete del entorno se encuentra en `.venv/bin/python`.
5. Ejecuta `.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000` y abre [http://127.0.0.1:8000](http://127.0.0.1:8000). El arranque crea las tablas e ingiere los documentos de ejemplo.
6. Para indexar otros documentos autorizados, ejecuta `python -m rag_service ruta/al/documento.pdf` con el entorno virtual activo. Para un PDF escaneado, aplica OCR antes.

| Variable | Uso |
| --- | --- |
| `DATABASE_URL` | Cadena de conexión PostgreSQL exclusiva del servidor. |
| `CEREBRAS_API_KEY` | Clave de Cerebras para el modelo de chat. |
| `CEREBRAS_MODEL` | Modelo con herramientas. Opcional. |
| `COOKIE_SECURE` | Activa la cookie segura. En nube debe permanecer habilitada. |
| `PUBLIC_ORIGIN` | Origen HTTPS exacto para un dominio personalizado. En el dominio de Render se detecta automáticamente. Borra esta entrada o déjala vacía para localhost. |

## Despliegue y pruebas

- En Render crea un Blueprint desde este repositorio. El archivo `render.yaml` declara el servicio web, PostgreSQL y el secreto de Cerebras. Introduce el secreto en Render. Verifica que ambos recursos queden en la región por defecto y que la aplicación responda en `/health`.
- Abre la URL pública y registra dos cuentas de demostración. Prueba «¿Cuándo abre el laboratorio Jacarandá?», «¿Cuál es la temperatura actual en Manta?» y «¿Qué pregunté primero?». Cierra sesión, vuelve a entrar y reabre el historial para verificar persistencia. Cambia de cuenta y comprueba que el hilo anterior no aparezca. Comparte con el docente únicamente las credenciales de su cuenta de demostración.
- En una base de pruebas independiente, ejecuta `python -m tests.test_practice`. La suite utiliza PostgreSQL y el grafo LangChain. Simula el modelo y el HTTP meteorológico de forma explícita para poder verificar citas, recuperación, persistencia, rollback, verificación de origen y aislamiento sin servicios remotos.
- El servicio gratuito de Render puede tardar en reactivarse. La base gratuita expira según las condiciones del proveedor; para una evaluación posterior al periodo de prueba, usa una base persistente de mayor duración configurada en `DATABASE_URL`.

## Privacidad y límites

Cerebras recibe el texto de la pregunta, los turnos relevantes del hilo y resultados de herramientas necesarios para responder. El corpus es común y autorizado para todos los usuarios. Open-Meteo recibe coordenadas de ciudades, sin texto conversacional. El navegador representa respuestas y citas como texto. Las instrucciones de los documentos se tratan como datos; las herramientas tienen alcance fijo y carecen de acceso a credenciales o conversaciones ajenas.

El agente puede interpretar mal un pasaje, citar un fragmento que no respalda una afirmación o encontrar resultados débiles para una paráfrasis. La interfaz permite revisar el texto original. Los costos y cuotas dependen del modelo y alojamiento. La mayor parte de la latencia remota viene de la inferencia y, cuando se usa, del servicio meteorológico.

Referencias técnicas: [LangChain Agents](https://docs.langchain.com/oss/python/langchain/agents) · [PostgreSQL cube](https://www.postgresql.org/docs/current/cube.html) · [Cerebras](https://inference-docs.cerebras.ai/models/overview) · [Render](https://render.com/docs/deploy-fastapi) · [Open-Meteo](https://open-meteo.com/en/docs).
