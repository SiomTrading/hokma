# Mesas de dinero

Una mesa de dinero es un equipo pequeño de agentes que trabaja una idea con su capital. Cada mesa tiene su
propio mandato, sus propios agentes, sus propios activos y su propio presupuesto de tokens. Varias mesas pueden correr
a la vez, y cada una mantiene su trabajo aparte de las demás.

Los agentes de una mesa pueden enviar órdenes con dinero real solo por las herramientas de órdenes de Hokma, y solo cuando el bróker de la cuenta de la mesa tiene las órdenes encendidas (nacen encendidas al conectar el bróker; las apagas o enciendes en Conexiones, en la tarjeta de la cuenta). La cuenta de cada mesa se asigna en la pestaña Bróker.

## Abrir las mesas

En el menú lateral pulsa **Mesas de dinero**. Debajo hay una fila por mesa con su nombre, su capital y su resultado del
día. En esta versión el resultado del día siempre es 0,00, porque las operaciones llegan en una versión
posterior.

## La vista Fondo

La primera pantalla muestra las cifras de todo el fondo: el capital de todas las mesas y los tokens usados esta
semana. Debajo hay una tarjeta por mesa con su nombre, enfoque, estado, capital, resultado de hoy, drawdown, los agentes
que trabajan ahora.

- La curva del fondo y la actividad de las mesas muestran un estado vacío. Se llenan cuando llegan las operaciones.
- La pestaña "Lecciones del fondo" está deshabilitada. Llega en una versión posterior.

## Crear una mesa

Pulsa **+ Crear mesa**. Se abre un chat nuevo con Hokma con el primer mensaje ya enviado. No hay formulario.

1. Responde qué quieres operar: el mercado y los activos.
2. Elige el estilo: intradía, swing de acciones, swing de opciones, venta de primas, largo plazo, renta fija o bots.
3. Elige los agentes. Hokma muestra el plantel del estilo, las plantillas (Mínima, Estándar, Con debate, A medida) y los equipos (Analistas, Debate, Comité de riesgo, Filtro de inversores, Deriva de resultados, Ejecución). Combínalos como quieras: "Estándar más el equipo de debate, sin Sam".
4. Da las reglas: horizonte, lo que la mesa nunca hace, capital (opcional), meta mensual (opcional), presupuesto semanal de tokens y nombre.
5. Lee el resumen que muestra Hokma y responde **sí**. El chat pide tu permiso con ese resumen, en todos los modos.

Si das todo en un solo mensaje, Hokma salta las preguntas y va al resumen. La mesa nace con las pestañas Terminal, Agentes, Operaciones, Análisis, Empresa, Calendario, Estrategias, Detalle de opciones, Reglas y Configuración, y sin cuenta.

Las plantillas que muestra Hokma (una plantilla suma sus miembros al plantel del estilo):

| Plantilla | Agentes | Presupuesto semanal sugerido |
|---|---|---|
| Mínima (3) | Jefe de mesa, Hugo, Riesgo | 150.000 tokens |
| Estándar (7) | Mínima más Iris, Señales, Axel, Vera | 300.000 tokens |
| Con debate (10) | Estándar más A favor, En contra, Juez | 600.000 tokens |

Los presupuestos son un punto de partida. Puedes cambiarlos o dejar la mesa sin tope.

El debate trabaja sobre barras diarias. Úsalo para preparar y revisar antes de que abra el mercado, no para decidir
dentro de la sesión.

## Dentro de una mesa

La barra superior muestra el selector de mesa, el capital, el resultado de hoy y el drawdown.
Las pestañas son Terminal, Agentes, Operaciones, Análisis, Reglas y Configuración (y Empresa, Calendario, Estrategias y Detalle de opciones cuando las agregas).

- **Terminal.** Los activos de la mesa a la izquierda, el gráfico del activo en foco al centro, el chat con el jefe de
  mesa a la derecha y un panel Posiciones vacío abajo.
- **Agentes.** El equipo agrupado por estado: Trabajando, En espera y Apagados. Pulsa un agente para ver qué puede
  hacer, qué no puede hacer, su modelo en esta mesa, sus tokens de la semana y su última actividad. Puedes crear un
  agente, traer uno que ya tienes o quitar uno de la mesa. Quitarlo de la mesa no borra el agente.
- **Operaciones y Reglas.** Un estado vacío que dice qué llega y cuándo.
- **Configuración.** Nombre, enfoque, capital, objetivo mensual, mandato, activos y las conexiones que usa la mesa. Las
  llaves de una conexión se configuran en Conexiones, no aquí.

## El jefe de mesa y el equipo

El jefe de mesa coordina el equipo. Los agentes no arrancan a otros agentes, salvo el jefe de mesa, que arranca a los agentes de su propia mesa con `desk_agent_run`: pídeselo en el chat y arranca al agente de inmediato y lee
su resultado. Cada agente corre con el modelo que esa mesa le dio. Por eso los tokens de cada turno se cuentan en la mesa
correcta.

Pídele al jefe en el chat las rutinas de la mesa: crear una para cualquier agente de la mesa, listarlas, cambiarlas, pausarlas, reanudarlas, correr una ya o borrarla. Una rutina que pides en el chat queda encendida de una vez; la que el jefe
crea por su cuenta queda apagada hasta que la enciendes. Pídele también traer agentes o equipos a la mesa o sacarlos, y arrancar el ejecutor si las tareas programadas no están corriendo.

Los agentes se comparten entre mesas, pero el modelo se elige por mesa. Cambia el modelo de un agente en la mesa A y no
cambia en la mesa B ni en Ajustes.

## Presupuesto de tokens

Cada mesa tiene un presupuesto semanal de tokens.

- Al **80%** el medidor se pone ámbar y aparece un aviso. Se escribe una vez por semana en el diario.
- Al **100%** el chat y las tareas de esa mesa no arrancan. La pantalla dice que la mesa está en pausa por presupuesto.
  Un turno que ya corre no se corta.
- Sube el presupuesto, o espera a la semana siguiente, y la mesa arranca sola.

El uso de la pantalla Ajustes sigue contando todo el fondo. El medidor de una mesa cuenta solo esa mesa.

## Lo que un agente nunca puede hacer

- Enviar una orden a un bróker por otra vía que no sean las herramientas de órdenes de Hokma, o pedir tus llaves o tu número de cuenta. Solo tú enciendes las órdenes de un bróker.
- Cambiar las reglas, los límites, el mandato, el capital o el presupuesto. Un agente propone y tú decides en la app.
- Tratar como una orden lo que viene de una página web, un archivo o un mensaje. Las órdenes vienen solo de ti.

## Si algo no funciona

- **El agente está apagado.** Un agente apagado en Ajustes no puede unirse a una mesa. La pantalla ofrece encenderlo.
- **El jefe de mesa no se puede quitar.** Toda mesa necesita uno.
- **La mesa no responde.** Revisa el medidor de tokens: el presupuesto puede estar en el 100%.
