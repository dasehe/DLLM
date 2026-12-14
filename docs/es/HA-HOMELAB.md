# Alta disponibilidad en un homelab o pequeña empresa

> English version: [../HA-HOMELAB.md](../HA-HOMELAB.md) · Referencia: [USO](USO.md#alta-disponibilidad-varios-orquestadores-solo-uno-manda)

DLLM está pensado para exprimir todas las máquinas de una LAN o VLAN y ejecutar modelos grandes. El orquestador es la pieza de la que depende el resto: si se cae, nadie puede
cargar ni preguntar nada hasta que lo notas. La **alta disponibilidad (HA)** mantiene un segundo orquestador listo para que eso no pase, con un coste casi nulo.

## ¿Merece la pena?
- **Sí**, si el clúster lo usan otras personas o servicios (un chat para la familia o el equipo, scripts, una automatización) y no quieres ser quien lo reinicia a las 3 de la madrugada.
- **No hace falta** si eres el único usuario y reiniciar te lleva un minuto. Todo lo de esta guía es opcional.

## Qué cuesta una reserva
Medido con procesos reales (Python 3.13, un contenedor LXC de 4 núcleos, dos nodos simulados y un modelo cargado):

| | RAM | CPU (media en 90 s) | Notas |
|---|---|---|---|
| Orquestador que manda | ~60 MiB (+ el servidor del modelo que lanza) | 0,2 % | el orquestador normal |
| **Reserva** | **~33 MiB** | **0,02 %** | un servidor pequeño que reenvía al activo, copia la configuración cada 10 s y lo vigila |
| Copia de la configuración | ~2 KiB aquí (decenas de KiB con muchos usuarios) | cada 10 s | el único tráfico periódico |

Una reserva es, en la práctica, **gratis**: puede vivir en una máquina que ya hace otra cosa (un nodo, una VM del NAS, un mini PC viejo). Solo cuesta algo **cuando toma el control**, porque
entonces hace de orquestador: necesita el llama.cpp de DLLM instalado (lo hace el instalador) y la RAM que pida el servidor del modelo, como cualquier orquestador.

## Cuántos orquestadores
**Dos.** Un clúster necesita al menos dos desde el principio, y con dos arbitran los propios nodos (no hace falta una tercera máquina ni «quórum»). Añade un tercero solo si quieres una segunda reserva.
El de prioridad 1 es el preferido; si vuelve tras un fallo lo hace como reserva (no recupera el mando solo: pásale el control cuando quieras).

## Los modelos: compártelos, no los copies
El orquestador que releva necesita los **ficheros** de los modelos para recargar lo que había cargado. Dos formas:

1. **Una carpeta compartida (recomendado).** Pon la carpeta de modelos en un NAS o disco compartido y da a **todos los orquestadores la misma ruta** (un montaje SMB/NFS). Después, en el panel,
   elige *Copiar modelos a las reservas → ninguno*: no hay nada que copiar ni disco duplicado.
2. **Copia automática.** Si no hay almacenamiento compartido, deja *los cargados*: cada reserva copia del activo solo los ficheros de los modelos cargados (reanudable, solo si tiene disco libre).
   Cuidado con modelos de 30–70 GB en discos pequeños: elige una reserva con hueco o usa la carpeta compartida.

## Una dirección fija para tus aplicaciones
Tus aplicaciones no deben preocuparse de quién manda. El clúster tiene una **IP fija** que solo pone en su tarjeta el orquestador activo (detalles en [USO](USO.md#dirección-fija-para-los-clientes-ip-flotante)):

- DLLM elige una **IP libre** al crear el clúster, o escribes la tuya.
- Ponla **fuera del rango DHCP del router** (o resérvala allí), en la **misma subred** que los orquestadores, y usa el **mismo puerto** en todos.
- Los orquestadores deben ser máquinas reales o virtuales. Un contenedor sin privilegios (p. ej. un LXC de Proxmox por defecto) no puede añadir IPs.
- Linux: ejecuta `dllm vip setup` una vez (sudo) si no lo hizo el instalador; Windows: nada que hacer.
- Sin IP fija también funciona todo: cualquier orquestador reenvía al activo, solo tienes que elegir qué dirección usar. Un nombre en el DNS que apunte a una dirección reservada en el router es otra opción válida.

## Puesta en marcha en cinco pasos
1. Instala DLLM en el orquestador principal y en el segundo (**la misma versión**; los nodos deben ser 0.49.0 o posterior, los anteriores se actualizan a mano).
2. En el principal: *Sistema → Alta disponibilidad → Crear clúster*. Ponle nombre y (opcional) escribe la IP fija. Muestra un **código de invitación**.
3. En el segundo: *Sistema → Alta disponibilidad → Unirme a un clúster existente*, pega el código. En segundos es una reserva.
4. En el principal, revisa la tabla: los dos miembros, el segundo *en espera* y sincronizado, y la dirección fija *puesta ahora*.
5. Apunta tus aplicaciones a `http://IP_FIJA:PUERTO/` y **pruébalo una vez**: usa *Pasarle el control* y comprueba que todo sigue respondiendo; luego devuélvesela.

## Mantenimiento sin cortes
- **Apagar o actualizar el activo a propósito:** en la tabla pulsa *Poner este en mantenimiento* (o *Pasarle el control*). Pasa el control a la reserva y se queda fuera de la carrera; haz lo que necesites. Al terminar, sácalo de mantenimiento.
- **No te fíes del apagado de Windows** para esto: Windows mata el proceso sin avisar y se trata como una caída (~25 s). Pasa el control antes.
- **Sacar una reserva un tiempo** (actualizaciones, moverla): márcala *Mantenimiento* para que no tome el control si el activo falla mientras tanto.
- **Actualizar DLLM:** mantén la misma versión en todos los orquestadores. Un buen orden: actualiza la reserva (en mantenimiento), pásale el control, actualiza el activo anterior y vuelve a ponerlo en servicio.

## Qué esperar cuando algo falla
| Qué pasa | Qué ves |
|---|---|
| Muere o se apaga la **máquina** activa | la reserva manda en ~15–25 s y la IP fija vuelve a contestar; un modelo cargado se restaura en 1–3 min (según su tamaño) |
| Muere el **proceso** activo pero la máquina sigue | lo mismo, más unos segundos mientras caduca la IP fija vieja |
| Pasas el control a propósito | unos segundos, sin reiniciar los modelos si esperas al panel |
| Se corta la red entre orquestadores (no hacia los nodos) | nada: los nodos siguen obedeciendo al activo; sin cerebro dividido |
| El activo pierde sus nodos (aislado) | a los 30–40 s toma el mando otra reserva que sí los alcanza; el panel avisa |

## Lista de comprobación si algo no funciona
- Relojes: no hace falta NTP (DLLM compensa las diferencias en sus mensajes); conviene sincronizarlos por los registros y los certificados.
- Cortafuegos: DLLM abre sus puertos; una reserva debe ser alcanzable por el puerto del panel desde los demás orquestadores.
- Misma subred y IP libre para la dirección fija; `dllm vip status` dice si esta máquina puede ponerla.
- `dllm ha status` muestra quién manda, la generación y quién contesta. Aparecen *nodos por reunir* si disolviste el clúster con algún nodo apagado: se les avisa cuando vuelvan.
- Los nodos anteriores a la 0.49.0 se marcan como sin protección: actualízalos a mano.
