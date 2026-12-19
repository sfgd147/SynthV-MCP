"""Run the actual installed Lua panel in a fake host. No SynthV dependency."""

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from bridge import Route, exchange
from settings import VERSION, panel_bytes, prepare_runtime

try:
    from lupa.lua54 import LuaRuntime
except ImportError:
    LuaRuntime = None

HOST = """
SV={QUARTER=705600000}
function SV:create(kind)
  if kind=="NoteGroup" then
    serial=serial+1
    return {getUUID=function() return ("%016x%016x"):format(serial,serial) end}
  end
  return {
    setEnabled=function(self,v) self.enabled=v end,
    setValue=function(self,v) self.text=v end,
    setValueChangeCallback=function(self,f) self.callback=f end
  }
end
function SV:setTimeout(ms,fn) tick=fn end
function SV:getHostInfo() return {hostVersion="mock"} end
function SV:getProject() return project end
function SV:getPlayback() return {getPlayhead=function() return 0 end,getStatus=function() return "stopped" end} end
function SV:getComputedPitchForGroup(ref,start,interval,count)
  seenStart=start
  if pending then return {} end
  return {[1]=63.25,[3]=0,[4]=62.125}
end
anchor="main"
filename="trial.svp"
g={getUUID=function() return anchor end,getNumNotes=function() return 0 end,getName=function() return "v" end}
ref={isInstrumental=function() return false end,getTarget=function() return g end,
     getTimeOffset=function() return 120 end,getPitchOffset=function() return 0 end}
mixer={getGainDecibel=function() return 0 end,getPan=function() return 0 end,
       isSolo=function() return false end,isMuted=function() return false end}
track={getMixer=function() return mixer end,getName=function() return "track" end,
       getNumGroups=function() return 1 end,getGroupReference=function() return ref end,
       isBounced=function() return false end,getDisplayOrder=function() return 1 end}
axis={getTempoMarkAt=function() return {bpm=120} end,getBlickFromSeconds=function() return 0 end,
      getSecondsFromBlick=function() return 0 end,getMeasureAt=function() return 0 end,
      getAllTempoMarks=function() return {} end,getAllMeasureMarks=function() return {} end}
project={getFileName=function() return filename end,getTrack=function() return track end,
         getNumTracks=function() return 1 end,getDuration=function() return 0 end,getTimeAxis=function() return axis end}
"""


@unittest.skipUnless(LuaRuntime, "Install requirements-dev.txt to run the Lua host tests")
class LuaPanel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.env = {"SYNTHV_MCP_HOME": str(Path(temp.name).resolve())}
        self.folder = prepare_runtime(self.env)
        self.lua, self.route = self.panel(7)

    def panel(self, pid):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.globals().serial = pid * 1000
        lua.execute(HOST)
        lua.execute(panel_bytes(self.env))
        lua.execute("ui=getSidePanelSectionState(); start=ui.rows[3].columns[1]; stop=ui.rows[4].columns[1]")
        start, stop = lua.globals().start, lua.globals().stop
        self.assertTrue(start.value.enabled)
        self.assertEqual(start.text.split("#")[1], stop.text.split("#")[1])
        start.value.callback()
        self.assertTrue(stop.value.enabled, lua.globals().ui.rows[2].columns[1].value.text)
        return lua, Route(pid, start.text.split("#")[1])

    async def send(self, name, args, host=None):
        lua, route = host or (self.lua, self.route)
        task = asyncio.create_task(exchange(name, args, self.folder, route, timeout=0.8))
        while not task.done():
            await asyncio.sleep(0.005)
            if lua.globals().stop.value.enabled:
                lua.globals().tick()
        return await task

    async def test_computed_pitch_absolute_timing_and_holes(self):
        state = await self.send("status", {})
        self.assertTrue(state["ok"], state)
        args = dict(project=state["project"], track=1, group=1, uuid="main", start=80, interval=5, frames=5)
        r = await self.send("computed_pitch", args)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["absolute_start"], 200)
        self.assertEqual(self.lua.globals().seenStart, 200)
        self.assertEqual(r["values"], [63.25, None, 0, 62.125, None])
        self.assertEqual([r["nonzero_frames"], r["zero_frames"], r["missing_frames"]], [2, 1, 2])
        self.lua.globals().pending = True
        r = await self.send("computed_pitch", args)
        self.assertFalse(r["ready"])
        self.assertEqual(r["values"], [])

    async def test_reconnect_and_same_filename_reload(self):
        a = await self.send("status", {})
        self.lua.globals().anchor = "reloaded"
        reply = await self.send("stop", {"project": a["project"]})
        self.assertEqual(reply["code"], "STALE_TOKEN")
        self.assertTrue(self.lua.globals().stop.value.enabled)
        b = await self.send("status", {})
        self.assertNotEqual(a["project"], b["project"])
        self.assertTrue((await self.send("stop", {"project": b["project"]}))["stopped"])
        self.assertTrue(self.lua.globals().start.value.enabled)
        self.lua.globals().start.value.callback()
        c = await self.send("status", {})
        self.assertNotEqual(b["project"], c["project"])

    async def test_two_panels_stay_connected(self):
        other = self.panel(8)
        other[0].globals().filename = "other.svp"
        a, b = await asyncio.gather(self.send("status", {}), self.send("status", {}, other))
        self.assertNotEqual(a["project"], b["project"])
        self.assertEqual((a["filename"], b["filename"]), ("trial.svp", "other.svp"))
        await self.send("stop", {"project": b["project"]}, other)
        self.assertEqual((await self.send("status", {}))["project"], a["project"])

    async def test_expiry_identity_version_and_replay(self):
        channel = self.route.channel
        mailbox = self.folder / f"request.{channel}.txt"
        for i, (ch, version, delta) in enumerate(
            [(channel, VERSION, -5), ("1" * 16, VERSION, 2), (channel, "3.0.0", 2), (channel, VERSION, 2)]
        ):
            rid = str(i) * 32
            text = (
                f"id={rid}\nchannel={ch}\nbridge_version={version}\nop=status\n"
                f"expires={int(time.time()) + delta}\n"
            )
            mailbox.write_bytes(text.encode())
            self.lua.globals().tick()
            reply = self.folder / (rid + ".json")
            self.assertEqual(reply.exists(), i == 3)
            if i == 3:
                self.assertEqual(json.loads(reply.read_bytes())["id"], rid)
                reply.unlink()
                self.lua.globals().tick()
                self.assertFalse(reply.exists())


if __name__ == "__main__":
    unittest.main()
