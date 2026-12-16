# Prueba del formulario MCP de Gaia

El formulario usa una base de datos de prueba. Abre la base en modo de solo lectura. Cada respuesta devuelve `authorized: false`.

La herramienta `gaia_preview_approval` solo recibe `approval_id`. El servidor busca la solicitud pendiente. Comprueba la sesión, el agente y el turno de prueba. También comprueba la huella de los datos guardados. El formulario muestra cada comando y su carpeta.

El servidor usa un identificador nuevo para cada formulario. Así puede ligar cada respuesta con su solicitud. **Details** vuelve a mostrar la solicitud con más datos. **Approve** devuelve `identity_unverified`. El mensaje de MCP indica qué respuesta llegó, pero no prueba quién la eligió.

## Prueba en Windows

Desde PowerShell, en la carpeta de Gaia, ejecuta:

```powershell
.venv\Scripts\python.exe -m pytest -n 0 -q tests/test_codex_form.py
```

Las pruebas crean una base temporal con datos ficticios. Prueban el servidor como proceso local y simulan las respuestas de un cliente. La prueba del servidor real se describe abajo. Falta comprobar cómo la aplicación de escritorio muestra el formulario.

Para una prueba con un cliente MCP, inicia el servidor desde la carpeta de Gaia:

```powershell
.venv\Scripts\python.exe -m codex.form --database C:\ruta\fixture.db --session test-session --agent test-agent --turn test-turn
```

Usa una base de prueba que tenga solicitudes pendientes para esos tres valores. El cliente debe declarar soporte para formularios MCP. Pasa el ID de una solicitud como `approval_id`.

Para parar la prueba, cierra el proceso del servidor. Si lo registraste en el cliente de prueba, quita esa entrada.

[Especificación de formularios MCP](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation)

## Prueba del servidor real de Codex

Desde la carpeta de Gaia, ejecuta:

```powershell
.venv\Scripts\python.exe -m codex.form_probe
```

La prueba usa el servidor de Codex 0.178.0-alpha.5 en Windows. Usa un modelo simulado en el mismo equipo y una carpeta temporal para `CODEX_HOME`. El cliente de prueba responde por entrada y salida estándar.

El servidor entregó dos eventos `mcpServer/elicitation/request` en el mismo turno. Cada formulario tuvo un ID distinto. El primero mostró el comando y su carpeta. Tras elegir **Details**, el segundo añadió los detalles. Tras elegir **Approve**, el modelo recibió `identity_unverified` y `authorized: false`. La base de prueba quedó idéntica.

La configuración de prueba usa `on-request`. Permite de forma automática solo la llamada que muestra el formulario de solo lectura. Con `never`, el servidor devolvió **Decline** sin pedir respuesta al cliente. El cliente de prueba acepta solo el formulario de Gaia. La prueba no aporta una prueba de identidad humana.

En el entorno limitado, Windows rechazó el inicio del proceso MCP con el error 5. La prueba pasó al ejecutar el mismo programa fuera de ese entorno limitado. La configuración de prueba siguió en su carpeta temporal y el entorno de comandos de Codex siguió en modo de solo lectura.

[Protocolo del servidor de Codex](https://learn.chatgpt.com/docs/app-server)
