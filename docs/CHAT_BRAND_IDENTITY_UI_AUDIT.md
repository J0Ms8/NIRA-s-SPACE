# NIRA SPACE — Auditoría UI: Chat Composer, Selector de Modelos e Identidad Visual Oficial

- **Fecha:** 2026-12-08
- **Rama independiente:** `feature/chat-composer-brand-identity` (base: `feature/post-b1-platform-integration` @ `98be54c`)
- **Rama `main`:** Intacta en `566966a` (sin merge ni push)
- **Documento fuente de identidad:** `c:\Users\JoshuaO\Desktop\brandbook nira space.pdf` (8 páginas)
- **Alcance:** Exclusivamente frontend + evidencia documental (`backend/`, `infra/`, `config/`, `legacy/`, `tools/` y `frontend/Dockerfile` sin modificaciones)

---

## 1. Resumen Ejecutivo

Se reubicó el selector principal de modelos desde la barra superior hacia la barra de controles integrada dentro del compositor inferior del chat (tomando como referencia la ergonomía de interacción de Claude, manteniendo estrictamente la identidad visual de **NIRA SPACE**) y se aplicó la paleta oficial, tipografía `IBM Plex Sans`, atmósfera nocturna sobria e isotipo oficial extraído sin alteraciones del brandbook.

Adicionalmente, durante la inspección de capturas previas en móvil (`before-mobile.png`), se detectó y corrigió un problema preexistente de responsividad: la barra lateral fija (`w-64`) y la lista de conversaciones (`w-72`) ocultaban por completo el panel principal del chat en pantallas `< lg`. Ambos paneles ahora operan como *drawers* responsivos en tablet/móvil y columnas fijas en escritorio.

---

## 2. Componentes Modificados y Agregados

| Archivo | Estado | Responsabilidad |
|---|---|---|
| `frontend/src/assets/nira-isotipo.png` | Agregado | Isotipo oficial original (`284×199`, RGBA transparente) extraído directamente de la página 4 de `brandbook nira space.pdf` (`xref=81`, `smask=529`, recorte exacto `(566, 64, 850, 263)`) sin reconstrucción ni deformación. |
| `frontend/src/app/layout.tsx` | Modificado | Carga `IBM_Plex_Sans` (pesos `400`, `500`, `600`, `700`) vía `next/font/google` con variable CSS `--font-ibm-plex-sans`, define fondo `#08090C` y texto `#F4F5F7`. |
| `frontend/src/app/globals.css` | Modificado | Define tokens `@theme inline` de Tailwind v4 y variables `:root` oficiales (7 colores base, gradientes dorados, anillos de foco, radios, escala tipográfica del brandbook, `.nira-nocturnal-canvas`, `.nira-gold-cta` y `.nira-composer-shell`). |
| `frontend/src/lib/model-utils.ts` | Modificado | Endurece `isManualSelectableModel` (`routable && enabled && availability_status === "available" && !execution_restricted && usage_mode ∈ {"both", "manual"}`) y agrega `getVerifiedCapabilitiesList`. |
| `frontend/src/components/SidebarNav.tsx` | Modificado | Reemplaza el punto cyan por el isotipo oficial + texto `NIRA SPACE` por separado con área de resguardo; aplica paleta oficial y soporte de drawer móvil (`open`, `onClose`). |
| `frontend/src/components/AppShell.tsx` | Modificado | Aplica `#08090C` / `.nira-nocturnal-canvas`, barra superior compacta para `< lg` con botón `Menu` + isotipo, y altura `h-[calc(100dvh-52px)] lg:h-screen` en rutas de chat para evitar recortes del compositor inferior. |
| `frontend/src/components/chat/ComposerModelSelector.tsx` | Agregado | Gatillo compacto integrado en la barra del compositor inferior + popover ascendente (`NIRA Auto`, cambio explícito a Manual, lista de modelos elegibles con runtime, badge semántico `available`, modalidades I/O y capacidades verificadas, o aviso honesto si no hay modelos ruteables). |
| `frontend/src/components/chat/RoutingDecisionPanel.tsx` | Modificado | Sustituye acentos cyan por tokens Dorado NIRA (`#EAB04D` / `#FFD27A`), Grafito (`#17191F`) y Pizarra (`#252832`), preservando alertas semánticas (rose para `unsupported`, amber para `fallback`). |
| `frontend/src/components/chat/ChatWorkspace.tsx` | Modificado | Elimina el `<select>` de la barra superior; simplifica el encabezado (botón `History` en `< xl`, selector `Auto / Manual`, estado de enrutamiento/modelo activo, `Server Context` y `Server Memory`); implementa compositor inferior unificado y responsive; comparte el estado único (`mode`, `selectedModelId`) con `ComposerModelSelector`. |

---

## 3. Tokens Visuales Reutilizables y Alineación con el Brandbook

### 3.1 Paleta Oficial (`globals.css`)

| Token / Variable CSS | Hex / Valor | Uso en Interfaz | Referencia Brandbook |
|---|---|---|---|
| `--color-nira-black` / `--nira-bg-primary` | `#08090C` | Fondo principal y sidebar | Negro espacial (Pág. 5) |
| `--color-nira-graphite` / `--nira-bg-surface` | `#17191F` | Tarjetas, compositor, popovers y paneles | Grafito (Pág. 5) |
| `--color-nira-slate` / `--nira-bg-elevated` | `#252832` | Bordes finos, chips, capas secundarias | Pizarra (Pág. 5) |
| `--color-nira-gold` / `--nira-accent-gold` | `#EAB04D` | Acento principal, tabs activos, foco y botones primarios | Dorado NIRA (Pág. 5) |
| `--color-nira-light-gold` / `--nira-accent-light-gold` | `#FFD27A` | Resaltado en enlaces, etiquetas de modelo y gradientes CTA | Oro claro (Pág. 5) |
| `--color-nira-smoke` / `--nira-text-primary` | `#F4F5F7` | Texto principal | Blanco humo (Pág. 5) |
| `--color-nira-mist` / `--nira-text-secondary` | `#A8ADB7` | Texto secundario, subtítulos y metadatos | Gris niebla (Pág. 5) |

### 3.2 Diferenciación Semántica Preservada

Siguiendo la regla de no reemplazar colores semánticos de forma indiscriminada:
- **Errores / Paro (`Stop`) / Bloqueos:** tonos *rose* (`rose-950/40`, `rose-800/70`, `rose-200`).
- **Advertencias / Fallback / Sin modelos ruteables:** tonos *amber* (`amber-950/30`, `amber-800/60`, `amber-200`).
- **Disponibilidad positiva (`available`):** tono *emerald* (`emerald-950/60`, `emerald-700/50`, `emerald-300`).

### 3.3 Tipografía y Logotipo

- **Tipografía:** `IBM Plex Sans` (`400`, `500`, `600`, `700`) verificada como cargada en `document.fonts` en ejecución viva (`loadedFontsCount: 3`, `ibmPlexLoaded: true`), con variables de escala documental (`40/48px`, `28/36px`, `20/28px`, `16/24px`, `14/20px`, `12/16px`).
- **Reglas de logotipo (Pág. 4):** El Hub muestra el **isotipo original** sin alterar proporciones (`284×199`, `naturalWidth: 284`, `naturalHeight: 199`) con espacio libre alrededor y el nombre **NIRA SPACE** separado en tipografía oficial.

---

## 4. Auditoría de Nivel de Esfuerzo de Inferencia (Sección 5)

Se inspeccionaron en modo lectura:
- `backend/app/gateway/routes/chat.py` (`ChatCompletionRequest`, líneas 37–51): solo expone `model`, `messages`, `stream`, `temperature`, `top_p`, `max_tokens`, `stop`, `tools`, `response_format`, `conversation_id`, `timeout_seconds`, `artifact_ids` y `use_server_context`.
- `backend/app/inference/schemas.py` (`GenerationRequest`, líneas 82–95): sin parámetros de esfuerzo de inferencia o razonamiento.
- Búsqueda en `backend/app/**/*.py` (`reasoning_effort|effort_level|inference_effort|thinking_budget`) y `backend/app/inference/**/*.py` (`effort|think|reason`): **0 coincidencias** en contratos de entrada.

**Decisión:** **No** se renderizó ningún control visual de nivel de esfuerzo en el compositor para evitar controles decorativos sin soporte real en backend ni modelos.

---

## 5. Resultados de Verificación

### 5.1 Estática y Build de Producción

| Prueba | Comando | Resultado |
|---|---|---|
| ESLint | `cd frontend && npm run lint` | **PASS** (`0` errores, `0` advertencias) |
| TypeScript | `cd frontend && npx tsc --noEmit` | **PASS** (`0` errores) |
| Build Next.js 15 (`standalone`) | `cd frontend && npm run build` | **PASS** (`13/13` rutas estáticas generadas) |
| Búsqueda de acentos cyan residuales | `Select-String ... -Pattern "cyan-"` en los 7 archivos intervenidos | **PASS** (`0` coincidencias) |
| Contenedor Docker Dev | `docker compose -f infra/docker-compose.yml --env-file .env.development up -d --no-deps --build frontend` + `--force-recreate frontend` | **PASS** (`nira-frontend` reconstruido y `healthy` en `127.0.0.1:3000`) |

### 5.2 Pruebas Funcionales y Responsivas en Navegador Real (Headless Chromium vía CDP)

> **Nota de herramienta:** Google Chrome en el host no estaba ejecutándose con `chrome://inspect/#remote-debugging` (`DevToolsActivePort` ausente), por lo que se utilizó el binario local de Chromium (`ms-playwright/chromium-1243/chrome-win64/chrome.exe`) controlado por CDP sobre el servidor real en `http://localhost:3000/chat` y backend en `http://localhost:8000`.

| Verificación | Resultado | Evidencia observada |
|---|---|---|
| Identidad aplicada en DOM | **PASS** | `bodyBg: rgb(8, 9, 12)`, `bodyColor: rgb(244, 245, 247)`, `IBM Plex Sans` cargada, isotipo `complete: true` (`284×199`), `consoleErrors: []`, `failedRequests: []`. |
| Selector retirado de barra superior | **PASS** | `topHasSelect: false`. El encabezado superior solo mantiene `History` (`< xl`), `Auto/Manual`, estado de ruta/modelo, `Server Context` y `Server Memory`. |
| Selector integrado en compositor inferior | **PASS** | `[aria-label="Model selector"]` presente dentro de `.nira-composer-shell`; popover se abre **hacia arriba** (`triggerTop: 843`, `listboxBottom: 835`). |
| Modo Auto real | **PASS** | Muestra `NIRA Auto` (`nira-auto`) activo en el popover y el estado `Intelligent routing via Laya + capability verification` en la barra superior. |
| Modo Manual real (entorno dev sin modelos Ollama activos) | **PASS** | `/api/v1/models` devolvió 3 modelos catalogados con `routable: false` (`nira-prime`, `nira-general`, `nira-embed`). Ninguno se expuso en Manual; se mostró honestamente el estado vacío guiado y el botón de envío quedó bloqueado en Manual al no haber modelo elegible. |
| Filtrado de elegibles y cambio entre modelos (fixture controlado `/api/v1/models` vía CDP Fetch) | **PASS** | Con 5 modelos de prueba (2 elegibles + 1 `auto`-only + 1 `catalogued` + 1 `disabled`), solo se listaron `["nira-general", "nira-prime"]`; cambiar entre `NIRA Prime Vision` → `NIRA General 32B` → `NIRA Auto` sincronizó estado único en compositor y encabezado superior. |
| Adjunto de archivos y Vault | **PASS** | Vault picker abre/cierra correctamente (`Attach from Files Vault`), subida real de archivo `.txt` a `POST /api/v1/files` (`201`) mostró el chip `nira-ui-test.txt` y adjunto en el turno enviado. |
| Envío de prompt / manejo SSE | **PASS (UI) / 503 runtime offline** | `POST /api/v1/conversations` (`201`) y envío de `POST /api/v1/chat/completions` ejecutado; el backend devolvió `503` con `"No enabled models are currently healthy/available in runtime"` (Ollama local sin modelos cargados), renderizado limpiamente en la tarjeta del asistente sin errores de consola. |
| Responsividad Desktop (`1440×900`) | **PASS** | `overflowDesktop: false`, compositor y popover alineados sin cortes. |
| Responsividad Tablet (`768×1024`) | **PASS** | `scrollWidth: 768 === innerWidth: 768` (`overflow: false`), navegación vía `Menu` y `History`. |
| Responsividad Mobile (`390×844`) | **PASS** | `scrollWidth: 390 === innerWidth: 390` (`overflow: false`). Corrige el bug previo donde las barras laterales fijas desplazaban todo el chat fuera de pantalla. |

---

## 6. Capturas Antes y Después

Todas las capturas se almacenan en `docs/screenshots/chat-brand-identity/`:
- Antes (Desktop `1440×900`): `docs/screenshots/chat-brand-identity/before-desktop.png`
- Antes (Mobile `390×844`): `docs/screenshots/chat-brand-identity/before-mobile.png`
- Después (Desktop `1440×900`): `docs/screenshots/chat-brand-identity/after-desktop.png`
- Después (Popover abierto en compositor): `docs/screenshots/chat-brand-identity/after-selector-open.png`
- Después (Popover con modelos elegibles en fixture CDP): `docs/screenshots/chat-brand-identity/after-selector-models-fixture.png`
- Después (Tablet `768×1024`): `docs/screenshots/chat-brand-identity/after-tablet.png`
- Después (Mobile `390×844`): `docs/screenshots/chat-brand-identity/after-mobile.png`

---

## 7. Integridad de Alcance y Observaciones

1. **Sin cambios fuera del frontend:** Ni `backend/`, ni `infra/`, ni `config/`, ni `legacy/`, ni `frontend/Dockerfile` fueron modificados.
2. **Otras rutas fuera del chat:** `AppShell` y `SidebarNav` actualizan la navegación global e identidad en todo el sitio; páginas específicas como `/auth` aún conservan estilos `zinc`/`cyan` previos al no formar parte de esta intervención focalizada.
3. **Pruebas locales con inferencia real:** Para probar streaming de tokens reales en modo Auto/Manual en este entorno local basta habilitar/descargar y marcar como saludable al menos un modelo en Ollama (`localhost:11434`) y en Model Governance.
