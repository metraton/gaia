# Gaia en Codex para Windows

**Versión de prueba. No usar en producción.** No hay una vía verificada para dar permiso desde la app. Un fallo del control puede dejar pasar el comando.

Revisión del 16 de diciembre de 2026. Gaia `v5.9.0-rc.1` en `feat/codex-host`. Base limpia `f1153afeedb9d70b8fbca309f0c6d6a5f8e88373`. Codex CLI `0.178.0-alpha.5`, app `26.1212.4238.0`, Python 3.13.3. El código fuente ya incluía reglas para herramientas de Codex. Añadí el adaptador y el registro. Claude Code sigue como opción predeterminada.

## Prueba en la carpeta instalada

**Lista para probar el formulario en el escritorio.** Abre [las instrucciones](INSTALL.md). La carpeta es `$HOME\Workspace\gaia-codex`. La frase de inicio es `Prueba Gaia`.

El programa verificó los 142 archivos de la instalación. Usó el servidor real de Codex con una configuración temporal y un modelo local simulado. El cliente de prueba comprobó la petición de abrir la herramienta de solo lectura. Después eligió detalles y aprobación. El resultado fue `identity_unverified` y `authorized: false`. La prueba no valida a una persona.

El programa comprobó que el modelo recibió el código nuevo que Gaia registró para ese turno. También comprobó los eventos SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, Stop, PreCompact y PostCompact en el mismo hilo. La compactación terminó. Falta validar la recuperación completa de un encargo real. La confianza temporal de los controles no se copió a la cuenta del usuario.

### Comandos de esta revisión

```powershell
Set-Location $HOME\Workspace\gaia
.\.venv\Scripts\python.exe -m codex.check_lab
.\.venv\Scripts\python.exe -m pytest -n 0 -q tests/test_codex_install.py tests/test_codex_demo.py tests/test_codex_form.py tests/test_codex_host.py
.\.venv\Scripts\ruff.exe check codex hooks/adapters/codex.py tests/test_codex*.py
```

- Pasaron las 32 pruebas de Codex. También pasaron Ruff, la compilación de Python y `git diff --check`.
- Una selección más amplia dio 273 aciertos y 2 omisiones. Las dos pruebas de uniones de Windows pasaron en la ejecución de las 32. Las selecciones se solapan.
- La ejecución general de ocho procesos con `--maxfail=40` se detuvo al 8 %. Registró 2068 aciertos, 87 fallos, 113 errores, 42 omisiones y 52 fallos previstos. El total de errores incluye repeticiones entre procesos. Tras corregir una colisión de nombres de Codex, una nueva búsqueda de pruebas detectó 26 067 casos seleccionados. Cinco archivos todavía requieren funciones de Unix que Windows no ofrece. Faltan `os.geteuid`, `pwd` o `resource`. La batería general queda incompleta.

### Comparación de los 778 casos de adaptadores

| Copia en Windows | Aciertos | Fallos | Errores | Registro |
|---|---:|---:|---:|---|
| Versión original en una carpeta temporal | 586 | 121 | 71 | original.log |
| Rama de Codex con el mismo aislamiento | 644 | 114 | 20 | adapters.log |
| Rama de Codex fuera del aislamiento | 656 | 102 | 20 | windows-adapters.log |

Los casos que fallaron o dieron error en la rama también fallaron o dieron error en la copia original. Se compararon los nombres de los casos sin la diferencia de ruta de la copia. Entre los problemas se encontraron rutas de Unix y falta de permisos para crear enlaces. La comparación no demuestra que todos los comportamientos sean iguales.

Los registros están en `.venv`. También se guardaron `lab.log`, `codex-final.log`, `labtests.log`, `layer1.log` y `collect2.log`. La prueba local no inicia clientes reales de Claude ni de OpenCode.

## Pruebas anteriores

1. La terminal ejecutó el programa real de Codex. Un servidor local hizo el papel del modelo. La prueba usó una carpeta temporal y una configuración propia. El adaptador rechazó tres comandos del coordinador. No hubo eventos posteriores para esos comandos. El archivo de prueba no apareció. Esto incluye dos lecturas que el coordinador de Gaia debe delegar.
2. En una prueba de control, el programa previo devolvió el código 1. Codex sí intentó los tres comandos. Windows impidió escribir el archivo. Los códigos fueron 1, 0 y 1. La ausencia del archivo por sí sola no demuestra que Gaia lo bloqueó. En una captura con el control inicial de diagnóstico, los eventos posteriores de las dos lecturas solo tenían texto. El adaptador registra un resultado desconocido si falta el código.
3. La pregunta nativa llegó a `PreToolUse`. En esta ejecución sin usuario no hubo una respuesta verificable. El servidor real de Codex envió dos formularios MCP. MCP es la conexión con la herramienta de Gaia. El cliente de prueba pidió detalles y luego aprobó. Gaia devolvió `authorized: false`. La base quedó intacta. [Prueba del formulario](FORM.md).
4. En otra prueba, simulé la respuesta de aprobación directamente en el núcleo de Gaia. PowerShell escribió una línea real en un archivo temporal. Antes del permiso hubo cero escrituras. Después hubo una. Cambiar sesión, agente, turno, comando o carpeta impidió usar el permiso. Repetirlo también falló. **Esa prueba no conecta la aprobación con Codex**. Las pruebas de dos formularios en orden inverso, rechazo, cancelación, cambio de datos y caducidad usaron respuestas simuladas.
5. Un agente real de esta conversación conservó una clave tras reanudarlo. La recuperó otra vez tras interrumpirlo. No probé la cadena completa con un encargo de Gaia, un permiso y el reinicio de la app.
6. El servidor de Codex reconoció las 43 habilidades sin errores. Envió al modelo local el nombre y la descripción de cada uno de los 9 perfiles. Detectó 10 controles del proyecto. Los marcó como pendientes de confianza. En la prueba de la terminal se habilitaron los controles revisados solo para esa ejecución. La instalación normal exige que el usuario los revise.
7. El servidor de Codex compactó un hilo temporal. El siguiente turno recibió el resumen simulado. Los controles de Gaia estaban sin activar en esa prueba. Otra prueba envió eventos ficticios al programa real de Gaia. La base conservó la pausa del agente. Falta verificar que el objetivo y el encargo se recuperen juntos tras una compactación real con Gaia.

## Estado de los eventos

| Evento | Estado | Alcance |
|---|---|---|
| SessionStart | Parcial | Inicio real. Aviso de límites y recuento por sesión. Reanudación simulada. |
| SessionEnd | Parcial | Cierre real normal. Se ajustó el tiempo a tres segundos. Falta el cierre forzado. |
| UserPromptSubmit | Parcial | Turno real. Falta un mensaje durante el trabajo. |
| PreToolUse | Parcial | Denegación real de Bash en PowerShell. Edición y otras herramientas con datos simulados. |
| PostToolUse | Parcial | Texto real sin código. Códigos estructurados y rechazo de duplicados con datos simulados. |
| PostToolUseFailure | Sin evento propio | Usa PostToolUse. No adivina el resultado a partir del texto. |
| SubagentStart | Parcial | Aviso y registro simulados. Falta ligar el encargo real. |
| SubagentStop | Parcial | Registra una pausa o un fin. Falta validar y cerrar el contrato. |
| PreCompact | Parcial | Evento real en el laboratorio. No guarda el objetivo en texto libre. |
| PostCompact | Parcial | Evento real en el laboratorio. No concede permisos. |
| Stop | Parcial | Fin de turno real. No cierra una tarea. |
| TaskCompleted | Sin soporte | No hay evento equivalente ni cierre explícito integrado. |

## Habilidades y perfiles

Todos los elementos de estas listas tienen estado **parcial**. Se verificó que Codex los carga. Queda pendiente probar cada trabajo de principio a fin. Los perfiles heredan los permisos y el modelo del entorno. Las instrucciones compartidas aún contienen ejemplos de otros entornos.

| Grupo | Elementos |
|---|---|
| Permisos y preguntas | brief-spec, orchestrator-present-approval, pending-approvals, security-tiers, subagent-request-approval |
| Agentes | agent-contract-handoff, agent-creation, agent-protocol, agent-response, dispatch |
| Trabajo y memoria | command-execution, execution, memory, session-channels, session-reflection |
| Mantenimiento | gaia-check, gaia-patterns, gaia-release, gaia-verify, skill-creation |
| Otras habilidades | blog-writing, cli-login, code-review, code-standards, deck-builder, fast-queries, gaia-audit, gaia-planner, gaia-research, ghostwriting, git-conventions, gmail-policy, gmail-triage, gws-setup, human-register, investigation, reminders, technical-explanation, technical-writing, ticket-writing, verification-oracle, verification-rubric, visual-verify |
| Perfiles | cloud-troubleshooter, developer, gaia-operator, gaia-orchestrator, gaia-planner, gaia-system, gaia-verifier, gitops-operator, platform-architect |

## Cómo repetir las pruebas

Usa PowerShell en el equipo de prueba. Los tres programas usan datos ficticios. No requieren tu cuenta. El segundo incluye un control que falla a propósito. Ejecuta estos programas solo en la copia revisada. No añadas otros controles a esa copia.

```powershell
Set-Location $HOME\Workspace\gaia
.\.venv\Scripts\python.exe -m codex.discovery
.\.venv\Scripts\python.exe -m codex.probe
.\.venv\Scripts\python.exe -m codex.form_probe
```

La primera ejecución general mostró errores en Windows. La detuve al 8 %. No hay un resultado completo de toda la batería. Antes de registrar Codex, pasaron 118 pruebas de adaptadores. Una de OpenCode falló al reemplazar el archivo de sesiones. Corregí el reemplazo en Windows. También adapté las rutas del programa de prueba de OpenCode y la carpeta personal temporal.

La selección final dio 213 pruebas correctas y 2 omitidas. Al repetir las 7 del instalador en un entorno que permite crear uniones de Windows, pasaron las 7. Son 215 casos distintos. Se probaron adaptadores y el puente de OpenCode con Bun. No se iniciaron los clientes reales de Claude Code ni OpenCode.

```powershell
$env:PYTHONUTF8 = "1"
$env:PATH = "$PWD\.venv\bun\node_modules\@oven\bun-windows-x64\bin;$PWD\.venv\Scripts;$env:PATH"
$env:USERPROFILE = "$PWD\.venv\localhome"
$env:HOME = $env:USERPROFILE
.\.venv\Scripts\python.exe -m pytest -n 0 -q tests/hooks/adapters/test_claude_code.py tests/hooks/adapters/test_opencode.py tests/hooks/adapters/test_host_capabilities.py tests/approvals/test_approval_core_contract.py tests/hooks/modules/session/test_session_registry.py tests/test_codex_install.py tests/test_codex_form.py tests/test_codex_host.py
```

Usa una ventana de PowerShell nueva para esa última prueba. Ciérrala al terminar. Los cambios de entorno solo duran en esa ventana.

## Qué falta para activar permisos

El cliente de escritorio debe mostrar el comando completo y la carpeta. Una persona debe elegir una opción. Gaia necesita verificar el origen de esa respuesta y ligarla al encargo real. La operación protegida debe exigir el permiso incluso si el control no arranca. El formulario de prueba nunca activa permisos. Tampoco se instala en tu cuenta.

El registro local conserva identificadores, resultados y huellas de llamadas en `GAIA_DATA_DIR\codex`. Por defecto usa `%USERPROFILE%\.gaia\codex`. No guarda la pregunta del usuario como permiso. El instalador no borra ese historial. Las pruebas usan carpetas temporales. [Instalar y deshacer en una carpeta de prueba](INSTALL.md).

Consulta los [límites de los controles de Codex](https://learn.chatgpt.com/docs/hooks) y el [protocolo del servidor](https://learn.chatgpt.com/docs/app-server).
