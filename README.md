# UniResearchAI � Pr�ctica 3

Asistente en espa�ol de la biblioteca ficticia del aula. Busca en documentos propios, consulta la temperatura actual de ciudades ecuatorianas y guarda conversaciones privadas. La carpeta de esta pr�ctica puede incorporarse bajo `UniResearchAI/Practica3_LangChain`.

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

- **Agente.** El prompt de `agent.py` define el papel educativo, el manejo de pasajes recuperados, la obligaci�n de citar y cu�ndo usar cada herramienta. LangChain selecciona la herramienta durante cada turno.
- **RAG.** `knowledge/` contiene tres documentos propios, ficticios y aptos para mostrar al docente. La ingesta acepta PDF con texto, TXT y Markdown. Conserva archivo, p�gina y fragmento. Para TXT y Markdown la p�gina l�gica es 1. La interfaz deja desplegar los pasajes y presenta las citas en texto.
- **Memoria.** El UUID de cada conversaci�n es el `thread_id`. `PostgresSaver` conserva mensajes y resultados de herramientas en PostgreSQL. El servidor exige sesi�n autenticada y comprueba el propietario antes de leer o actualizar el hilo. Un bloqueo y una transacci�n serializan los turnos de un mismo hilo.
- **Usuarios.** El registro usa un nombre de usuario y una contrase�a con hash scrypt y sal individual. El token de sesi�n es aleatorio, su resumen se conserva en PostgreSQL y se revoca al cerrar sesi�n. La cookie es HttpOnly, SameSite=Strict y Secure en la nube. Los POST verifican el origen y los intentos de acceso est�n limitados. Para esta pr�ctica, la pol�tica es un m�ximo de 24 preguntas por conversaci�n.
- **Herramienta externa.** `clima` consulta Open-Meteo con coordenadas p�blicas de ciudades autorizadas. Env�a exclusivamente coordenadas p�blicas y par�metros meteorol�gicos. Los resultados muestran hora local y temperatura estimada.

## Fragmentaci�n y b�squeda

Se usa `RecursiveCharacterTextSplitter` con **550 caracteres** y **80 de solapamiento**. El tama�o mantiene cerca un subt�tulo y sus oraciones en documentos breves. Los 80 caracteres, cerca del 15 % del tama�o m�ximo, reducen la p�rdida de contexto entre cortes. Se conserva el l�mite de p�gina y el solapamiento real depende de los separadores elegidos.

La funci�n de embedding codifica palabras y trigramas de caracteres en **96 dimensiones** mediante hashing con signo y normalizaci�n L2. Es un embedding l�xico calculado en el servidor para el corpus breve de la pr�ctica. Maneja acentos, variantes ortogr�ficas y coincidencias parciales. Su cobertura de sin�nimos es limitada. PostgreSQL almacena cada vector con la extensi�n `cube`, aplica un �ndice **GiST** y ordena por distancia euclidiana con `<->`. Para vectores unitarios, ese orden coincide con el de similitud coseno. La herramienta devuelve hasta cuatro pasajes con distancia de hasta 1,28. Ese umbral fue elegido para este corpus de demostraci�n. Una huella de archivo y configuraci�n hace que la ingesta sea idempotente.

## Ejecutar en local

1. Instala Python 3.12 y PostgreSQL 17 con la extensi�n `cube` (incluida en el instalador est�ndar y disponible como extensi�n de Render Postgres).
2. Crea una base y un usuario exclusivos para la pr�ctica. Instala `cube` con `CREATE EXTENSION IF NOT EXISTS cube;` si tu cuenta de aplicaci�n carece de ese permiso. Concede a la cuenta de la aplicaci�n permisos sobre su propio esquema.
3. Crea un entorno virtual y configura el archivo de variables. En PowerShell:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   Copy-Item .env.example .env
   ```

4. Completa `.env` con las variables de la tabla. Para HTTP local configura `COOKIE_SECURE=false`. En Linux, el int�rprete del entorno se encuentra en `.venv/bin/python`.
5. Ejecuta `.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000` y abre [http://127.0.0.1:8000](http://127.0.0.1:8000). El arranque crea las tablas e ingiere los documentos de ejemplo.
6. Para indexar otros documentos autorizados, ejecuta `python -m rag_service ruta/al/documento.pdf` con el entorno virtual activo. Para un PDF escaneado, aplica OCR antes.

| Variable | Uso |
| --- | --- |
| `DATABASE_URL` | Cadena de conexi�n PostgreSQL exclusiva del servidor. |
| `CEREBRAS_API_KEY` | Clave de Cerebras para el modelo de chat. |
| `CEREBRAS_MODEL` | Modelo con herramientas. Opcional. |
| `COOKIE_SECURE` | Activa la cookie segura. En nube debe permanecer habilitada. |
| `PUBLIC_ORIGIN` | Origen HTTPS exacto para un dominio personalizado. En el dominio de Render se detecta autom�ticamente. Borra esta entrada o d�jala vac�a para localhost. |

## Despliegue y pruebas

- En Render crea un Blueprint desde este repositorio. El archivo `render.yaml` declara el servicio web, PostgreSQL y el secreto de Cerebras. Introduce el secreto en Render. Verifica que ambos recursos queden en la regi�n por defecto y que la aplicaci�n responda en `/health`.
- Abre la URL p�blica y registra dos cuentas de demostraci�n. Prueba ��Cu�ndo abre el laboratorio Jacarand�?�, ��Cu�l es la temperatura actual en Manta?� y ��Qu� pregunt� primero?�. Cierra sesi�n, vuelve a entrar y reabre el historial para verificar persistencia. Cambia de cuenta y comprueba que el hilo anterior no aparezca. Comparte con el docente �nicamente las credenciales de su cuenta de demostraci�n.
- En una base de pruebas independiente, ejecuta `python -m tests.test_practice`. La suite utiliza PostgreSQL y el grafo LangChain. Simula el modelo y el HTTP meteorol�gico de forma expl�cita para poder verificar citas, recuperaci�n, persistencia, rollback, verificaci�n de origen y aislamiento sin servicios remotos.
- El servicio gratuito de Render puede tardar en reactivarse. La base gratuita expira seg�n las condiciones del proveedor; para una evaluaci�n posterior al periodo de prueba, usa una base persistente de mayor duraci�n configurada en `DATABASE_URL`.

## Privacidad y l�mites

Cerebras recibe el texto de la pregunta, los turnos relevantes del hilo y resultados de herramientas necesarios para responder. El corpus es com�n y autorizado para todos los usuarios. Open-Meteo recibe coordenadas de ciudades, sin texto conversacional. El navegador representa respuestas y citas como texto. Las instrucciones de los documentos se tratan como datos; las herramientas tienen alcance fijo y carecen de acceso a credenciales o conversaciones ajenas.

El agente puede interpretar mal un pasaje, citar un fragmento que no respalda una afirmaci�n o encontrar resultados d�biles para una par�frasis. La interfaz permite revisar el texto original. Los costos y cuotas dependen del modelo y alojamiento. La mayor parte de la latencia remota viene de la inferencia y, cuando se usa, del servicio meteorol�gico.

Referencias t�cnicas: [LangChain Agents](https://docs.langchain.com/oss/python/langchain/agents) � [PostgreSQL cube](https://www.postgresql.org/docs/current/cube.html) � [Cerebras](https://inference-docs.cerebras.ai/models/overview) � [Render](https://render.com/docs/deploy-fastapi) � [Open-Meteo](https://open-meteo.com/en/docs).
