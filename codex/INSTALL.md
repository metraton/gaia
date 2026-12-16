# Probar Gaia en Codex para Windows

## Preparar la prueba de escritorio

En PowerShell, usa la copia de Gaia en $HOME\Workspace\gaia con el entorno de Python en .venv. Si ya instalaste la prueba, omite estos comandos.

~~~powershell
Set-Location $HOME\Workspace\gaia
git init -b main ..\gaia-codex
.\.venv\Scripts\python.exe .\codex\install.py install --demo --project ..\gaia-codex
~~~

Abre `$HOME\Workspace\gaia-codex` como proyecto de Codex. El código fuente está en la carpeta vecina `gaia`. Conserva las dos carpetas.

1. Revisa los 10 controles del proyecto en **Settings > Hooks**. Confía solo en los que llaman a `$HOME\Workspace\gaia\.venv\Scripts\python.exe` con `$HOME\Workspace\gaia\codex\hook.py`. La prueba automática usó otra configuración que ya se borró.
2. Inicia un chat en ese proyecto. Escribe solo **Prueba Gaia**.
3. Busca un código que empiece por `GAIA-`. El control de inicio de turno lo genera al recibir esa frase.
4. Si Codex pide permiso para abrir `gaia_preview_approval`, comprueba que el servidor sea `gaia` y que el valor de `approval_id` sea `demo`. Permite esa llamada una vez.
5. Elige **details** y después **approve** en el formulario de prueba. La herramienta debe devolver `identity_unverified` y `authorized: false`. También puedes repetir la prueba con **reject** o cancelar.

La prueba solo muestra un comando ficticio. No autorices acciones de terminal. Si falta el código o el formulario, anota qué apareció. Una respuesta de chat no prueba por sí sola que el control funcionó.

Para quitar esta instalación, cierra el proyecto. Ejecuta en PowerShell

```powershell
Set-Location $HOME\Workspace\gaia
.\.venv\Scripts\python.exe .\codex\install.py uninstall --project $HOME\Workspace\gaia-codex
```

Para repetir la instalación con el formulario, usa `install --demo` en lugar de `uninstall`. La configuración del formulario solo se crea si no existe `.codex/config.toml`.

## Otra carpeta de prueba sin formulario

Usa un proyecto de prueba. Ejecuta estos comandos en PowerShell desde la raíz del código fuente de Gaia. Usa su entorno Python `.venv`.

```powershell
$GaiaCodexTestProject = Join-Path $env:TEMP ("gaia-codex-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $GaiaCodexTestProject | Out-Null
.\.venv\Scripts\python.exe .\codex\install.py install --project $GaiaCodexTestProject
```

Abre esa carpeta en Codex. Marca el proyecto como de confianza. Revisa los hooks en **Settings > Hooks** en la aplicación o con `/hooks` en la terminal. Aprueba los hooks del proyecto de prueba si sus comandos apuntan al Python y al código fuente de Gaia que elegiste. [Documentación de hooks de Codex](https://learn.chatgpt.com/docs/hooks)

El instalador registra diez eventos en `.codex/hooks.json`. Cada uno llama a `codex/hook.py` con el Python que usaste para instalar. Los comandos usan rutas absolutas. Mantén el código fuente y el entorno Python en sus rutas actuales durante la prueba. Las rutas con espacios usan sintaxis de PowerShell en Windows. Su ejecución por el cliente queda por verificar.

El instalador copia las habilidades en `.agents/skills` y crea los perfiles en `.codex/agents`. Los perfiles heredan el modelo y los permisos de Codex. Las instrucciones de los perfiles no aplican las listas de herramientas de Claude. La compatibilidad de cada perfil y habilidad requiere pruebas en Codex. [Documentación de subagentes de Codex](https://learn.chatgpt.com/docs/agent-configuration/subagents)

La prueba no instala un servidor MCP. Las preguntas de Codex sirven para aclarar dudas. Gaia todavía requiere una vía verificada para permitir acciones protegidas. Mantén esas acciones bloqueadas durante la prueba.

## Deshacer

Cierra el proyecto de prueba en Codex. Desde la raíz del código fuente de Gaia, ejecuta lo siguiente.

```powershell
.\.venv\Scripts\python.exe .\codex\install.py uninstall --project $GaiaCodexTestProject
```

El instalador se detiene si ya existe un archivo de destino o una carpeta de habilidad del mismo nombre. Rechaza enlaces y uniones de Windows. La desinstalación usa `.codex/gaia-install.json` para quitar solo los archivos que Gaia creó y que conservan su contenido original. Si la salida dice `Kept`, revisa ese archivo. Puede quedar alguna carpeta vacía.
