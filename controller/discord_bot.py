"""
HVAC Discord Bot - Pi 4
=========================
Provides Discord slash commands to monitor sensor data and
control HVAC registers remotely.

Setup:
  1. Create a Discord bot at https://discord.com/developers/applications
  2. Enable MESSAGE CONTENT intent under Bot settings
  3. Copy the bot token into a .env file or set DISCORD_TOKEN env var
  4. Invite the bot to your server with the applications.commands scope

Dependencies:
  pip install discord.py python-dotenv pyserial

Run:
  python3 discord_bot.py
"""

import os
import discord
from discord import app_commands
from dotenv import load_dotenv
from hvac_controller import HVACController

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

if not TOKEN:
    raise RuntimeError(
        "Missing DISCORD_TOKEN. Create a .env file with:\n"
        "DISCORD_TOKEN=your_bot_token_here"
    )


# ── BOT SETUP ────────────────────────────────────────────────────────
intents = discord.Intents.default()
intents.message_content = True

bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)

# Initialize the HVAC controller (connects to Picos over USB serial)
hvac = HVACController()

# Valid room choices for slash command autocomplete
ROOM_CHOICES = [
    app_commands.Choice(name="Room 1", value="room1"),
    app_commands.Choice(name="Room 2", value="room2"),
    app_commands.Choice(name="Room 3", value="room3"),
]


# ── EVENTS ───────────────────────────────────────────────────────────
@bot.event
async def on_ready():
    print(f"Bot logged in as {bot.user}")
    hvac.connect_all()
    hvac.start_polling(interval=5)

    # Sync slash commands with Discord
    try:
        synced = await tree.sync()
        print(f"Synced {len(synced)} slash commands")
    except Exception as e:
        print(f"Command sync failed: {e}")

    print("HVAC Bot is ready.")


# ── SLASH COMMANDS ───────────────────────────────────────────────────

@tree.command(name="status", description="Get the status of all rooms")
async def cmd_status(interaction: discord.Interaction):
    """Show temperature, occupancy, and register state for every room."""
    await interaction.response.defer()

    all_status = hvac.get_all_status()
    embed = discord.Embed(
        title="🏠 HVAC System Status",
        color=discord.Color.blue(),
    )

    for room_id, status in all_status.items():
        label = room_id.replace("room", "Room ")

        if status is None:
            embed.add_field(
                name=f"❌ {label}",
                value="*Node offline*",
                inline=False,
            )
            continue

        cached = " *(cached)*" if status.get("cached") else ""
        occupancy = "🟢 Yes" if status.get("occupied") else "⚫ No"
        mode = "Local (auto)" if status.get("local_mode") else "Remote"
        servo = status.get("servo_pos", "?")

        # Register openness as a percentage
        register_pct = round((servo / 90) * 100) if isinstance(servo, (int, float)) else "?"

        occupants = status.get("occupants", 0)
        people_str = f"{occupants} occupant{'s' if occupants != 1 else ''}"

        air = status.get("air_mode", "?")
        air_icon = "❄️" if air == "cooling" else "🔥" if air == "heating" else "❓"
        target = status.get("target_temp_c")
        target_f = round(target * 9 / 5 + 32, 1) if target is not None else "?"

        text = (
            f"🌡️ **{status.get('temp_f', '?')}°F** "
            f"({status.get('temp_c', '?')}°C) → 🎯 {target_f}°F\n"
            f"👤 Occupancy: {people_str} — {occupancy}\n"
            f"🎛️ Register: {register_pct}% open ({servo}°)\n"
            f"{air_icon} Duct air: **{air}** · ⚙️ Mode: {mode}{cached}"
        )
        embed.add_field(name=f"📍 {label}", value=text, inline=False)

    await interaction.followup.send(embed=embed)


@tree.command(name="temperature", description="Get temperature for a specific room")
@app_commands.describe(room="Which room to check")
@app_commands.choices(room=ROOM_CHOICES)
async def cmd_temperature(interaction: discord.Interaction, room: str):
    """Get the current temperature of a specific room."""
    status = hvac.get_room_status(room)
    label = room.replace("room", "Room ")

    if status is None:
        await interaction.response.send_message(
            f"❌ **{label}** is not responding.", ephemeral=True
        )
        return

    await interaction.response.send_message(
        f"🌡️ **{label}**: {status.get('temp_f', '?')}°F "
        f"({status.get('temp_c', '?')}°C)"
    )


@tree.command(name="occupancy", description="Check if a room is occupied")
@app_commands.describe(room="Which room to check")
@app_commands.choices(room=ROOM_CHOICES)
async def cmd_occupancy(interaction: discord.Interaction, room: str):
    """Check occupancy status of a specific room."""
    status = hvac.get_room_status(room)
    label = room.replace("room", "Room ")

    if status is None:
        await interaction.response.send_message(
            f"❌ **{label}** is not responding.", ephemeral=True
        )
        return

    occupied = status.get("occupied", False)
    occupants = status.get("occupants", 0)
    emoji = "🟢" if occupied else "⚫"
    word = "occupied" if occupied else "unoccupied"

    msg = f"{emoji} **{label}** is currently **{word}**."
    if occupied:
        msg += f"\n👤 **{occupants}** occupant{'s' if occupants != 1 else ''} detected"

    await interaction.response.send_message(msg)


@tree.command(name="set_register", description="Set a room's register (0=closed, 100=fully open)")
@app_commands.describe(room="Which room", percent="0-100, how open the register should be")
@app_commands.choices(room=ROOM_CHOICES)
async def cmd_set_register(interaction: discord.Interaction, room: str, percent: int):
    """Remotely adjust a room's HVAC register."""
    label = room.replace("room", "Room ")

    if not 0 <= percent <= 100:
        await interaction.response.send_message(
            "⚠️ Percent must be between 0 and 100.", ephemeral=True
        )
        return

    # Convert percentage to servo degrees
    degrees = round((percent / 100) * 90)

    await interaction.response.defer()
    result = hvac.set_register(room, degrees)

    if result and result.get("status") == "ok":
        await interaction.followup.send(
            f"✅ **{label}** register set to **{percent}%** open."
        )
    else:
        await interaction.followup.send(
            f"❌ Failed to set register for **{label}**. Node may be offline."
        )


@tree.command(name="set_target", description="Set a room's target temperature (°F)")
@app_commands.describe(room="Which room", temp_f="Target temperature in Fahrenheit")
@app_commands.choices(room=ROOM_CHOICES)
async def cmd_set_target(interaction: discord.Interaction, room: str, temp_f: int):
    """Set a target temperature for a room's local thermostat control."""
    label = room.replace("room", "Room ")
    temp_c = round((temp_f - 32) * 5 / 9, 1)

    await interaction.response.defer()
    result = hvac.set_room_target(room, temp_c)

    if result and result.get("status") == "ok":
        # Also switch to local mode so the Pico manages itself
        hvac.set_room_mode(room, local=True)
        await interaction.followup.send(
            f"🎯 **{label}** target set to **{temp_f}°F** ({temp_c}°C). "
            f"Local control enabled."
        )
    else:
        await interaction.followup.send(
            f"❌ Failed to set target for **{label}**."
        )


@tree.command(name="mode", description="Switch a room between local and remote control")
@app_commands.describe(room="Which room", mode="Control mode")
@app_commands.choices(
    room=ROOM_CHOICES,
    mode=[
        app_commands.Choice(name="Local (Pico manages itself)", value="local"),
        app_commands.Choice(name="Remote (manual control only)", value="remote"),
    ],
)
async def cmd_mode(interaction: discord.Interaction, room: str, mode: str):
    """Switch between local autonomous control and remote-only control."""
    label = room.replace("room", "Room ")
    is_local = mode == "local"

    result = hvac.set_room_mode(room, local=is_local)

    if result and result.get("status") == "ok":
        mode_desc = "local (autonomous)" if is_local else "remote (manual)"
        await interaction.response.send_message(
            f"⚙️ **{label}** switched to **{mode_desc}** control."
        )
    else:
        await interaction.response.send_message(
            f"❌ Failed to change mode for **{label}**.", ephemeral=True
        )


@tree.command(name="nodes", description="Show which Pico nodes are connected")
async def cmd_nodes(interaction: discord.Interaction):
    """Display connection status of all Pico nodes."""
    room_status = hvac.get_room_names()

    lines = []
    for room_id, connected in room_status.items():
        label = room_id.replace("room", "Room ")
        icon = "🟢" if connected else "🔴"
        state = "online" if connected else "offline"
        lines.append(f"{icon} **{label}**: {state}")

    await interaction.response.send_message(
        "**Node Status**\n" + "\n".join(lines)
    )


@tree.command(name="reconnect", description="Try to reconnect a disconnected node")
@app_commands.describe(room="Which room to reconnect")
@app_commands.choices(room=ROOM_CHOICES)
async def cmd_reconnect(interaction: discord.Interaction, room: str):
    """Attempt to reconnect a Pico node."""
    label = room.replace("room", "Room ")
    await interaction.response.defer()

    success = hvac.reconnect_node(room)
    if success:
        await interaction.followup.send(f"🟢 **{label}** reconnected.")
    else:
        await interaction.followup.send(f"🔴 **{label}** reconnection failed.")


# ── RUN ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("Starting HVAC Discord Bot...")
    bot.run(TOKEN)
