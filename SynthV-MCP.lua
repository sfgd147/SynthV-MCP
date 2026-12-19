-- Synthesizer V Studio 2 Pro: local, opt-in MCP panel. No code execution or network.
local ROOT
local PATHS = __SYNTHV_MCP_RUNTIME__
local MARKER = "__SYNTHV_MCP_MARKER__"
local POLL_MS = 75
local RANGES = {loudness={-48,12}, tension={-1,1}, breathiness={-1,1},
                gender={-1,1}, pitchDelta={-1200,1200}}
local VOICE_FIELDS={loudness="paramLoudness",tension="paramTension",
                    breathiness="paramBreathiness",gender="paramGender",tone_shift="paramToneShift"}
local MODE_FIELDS={"pitch","timbre","pronunciation"}
local channel, owner, session, path, anchor, message, startButton, stopButton
local count, lastId = 0, nil
local VERSION = "4.0.0"
local NULL = {}

function getClientInfo()
  return {name="SynthV MCP 4", author="SynthV MCP contributors", versionNumber=4,
          minEditorVersion=131330, type="SidePanelSection"}
end

local function check(ok, what)
  if not ok then error(what, 0) end
  return ok
end
local function finite(n)
  return type(n)=="number" and n==n and math.abs(n)<math.huge
end
local function number(s, lo, hi, key, integral)
  local x=tonumber(s)
  check(finite(x) and x>=lo and x<=hi and (not integral or math.floor(x)==x),
        "Invalid "..key.." ("..lo..".."..hi..")")
  return x
end

-- Only serialize our own fixed-schema responses. Empty tables represent lists.
local function json(o)
  if o==NULL then return "null" end
  local kind=type(o)
  if kind=="string" then
    local escaped=o:gsub('[%z\1-\31\\"]',function(c) return ("\\u%04x"):format(c:byte()) end)
    return '"'..escaped..'"'
  elseif kind=="boolean" then return tostring(o)
  elseif kind=="number" and finite(o) then return tostring(o)
  elseif kind=="table" then
    local list={}
    if #o>0 or next(o)==nil then
      for i=1,#o do list[i]=json(o[i]) end
      return "["..table.concat(list,",").."]"
    end
    for k,v in pairs(o) do list[#list+1]=json(k)..":"..json(v) end
    return "{"..table.concat(list,",").."}"
  end
  return "null"
end

local function read(name, size)
  local f=io.open(ROOT..name,"rb")
  if not f then return nil end
  local data=f:read(size+1)
  f:close()
  if data and #data<=size then return data end
end
local function write(name, data)
  local f=check(io.open(ROOT..name,"wb"), "Cannot write bridge runtime file")
  local ok=f:write(data)
  check(f:close() and ok, "Bridge output failed")
end
local function parse(data)
  local q={}
  for key,v in data:gmatch("([a-z_0-9]+)=([^\r\n]*)") do
    q[key]=v:gsub("%%(%x%x)", function(c) return string.char(tonumber(c,16)) end)
  end
  if q.id and #q.id==32 and q.id:match("^[a-f0-9]+$") then return q end
end
local function newToken()
  -- Generate a host UUID without attaching anything to the project.
  local ok,id=pcall(function() return SV:create("NoteGroup"):getUUID() end)
  if ok and type(id)=="string" then
    local hex=id:lower():gsub("[^0-9a-f]","")
    if #hex==32 and not hex:match("^0+$") then return hex end
  end
  return ("%08x%08x%08x%08x"):format(os.time(),math.random(0,0x7fffffff),
                  math.random(0,0x7fffffff),math.random(0,0x7fffffff))
end
local function mixerInfo(track,index)
  local m=track:getMixer()
  return {track=index,name=track:getName(),gain_db=m:getGainDecibel(),pan=m:getPan(),
          muted=m:isMuted(),solo=m:isSolo(),bounced=track:isBounced(),
          display_order=track:getDisplayOrder()}
end
-- Identity is optional. A voice-parameter object and its vocal modes do not identify a singer.
local function databaseInfo(v)
  local db=v.database or v.voiceDatabase
  local name,version=v.databaseName or v.singerName,v.databaseVersion or v.singerVersion
  if type(db)=="table" then name,version=db.name,db.version
  elseif type(db)=="string" then name=db end
  if type(name)=="string" and name~="" then
    return {name=name,version=version and tostring(version) or nil}
  end
end
local function voiceInfo(v)
  local info={database=databaseInfo(v),modes={},singers=v.singers,spacing=v.spacing}
  for field,key in pairs(VOICE_FIELDS) do info[field]=v[key] end
  for name,values in pairs(v.vocalModeParams or {}) do
    if type(name)=="string" and type(values)=="table" then
      local mode={name=name}
      for _,key in ipairs(MODE_FIELDS) do mode[key]=values[key] end
      info.modes[#info.modes+1]=mode
    end
  end
  table.sort(info.modes,function(a,b) return a.name<b.name end)
  return info
end
local function playbackInfo(axis)
  local playback=SV:getPlayback()
  local seconds=playback:getPlayhead()
  local blick=axis:getBlickFromSeconds(seconds)
  return {status=playback:getStatus(),seconds=seconds,blick=blick,beat=blick/SV.QUARTER,
          bpm=axis:getTempoMarkAt(blick).bpm}
end
local function timeline(axis)
  local tempos,meters={},{}
  for i,t in ipairs(axis:getAllTempoMarks()) do
    tempos[i]={beat=t.position/SV.QUARTER,blick=t.position,seconds=t.positionSeconds,bpm=t.bpm}
  end
  -- Normalize the first measure to 1 independently of the host index base.
  local base=axis:getMeasureAt(0)
  for i,m in ipairs(axis:getAllMeasureMarks()) do
    meters[i]={measure=m.position-base+1,blick=m.positionBlick,
               numerator=m.numerator,denominator=m.denominator}
  end
  return {tempos=tempos,meters=meters}
end
local function status(p)
  local tracks={}
  for t=1,p:getNumTracks() do
    local track=p:getTrack(t)
    local groups={}
    for g=1,track:getNumGroups() do
      local r=track:getGroupReference(g)
      local info={group=g, instrumental=r:isInstrumental(), notes=0, name="", uuid=""}
      if not info.instrumental then
        local group=r:getTarget()
        info.name=group:getName()
        info.uuid=group:getUUID()
        info.notes=group:getNumNotes()
        info.timeOffset=r:getTimeOffset()
        info.pitchOffset=r:getPitchOffset()
        local ok,v=pcall(function() return r:getVoice() end)
        if ok and v then
          info.database=databaseInfo(v)
          info.singers=v.singers
          info.spacing=v.spacing
        end
      end
      groups[g]=info
    end
    tracks[t]=mixerInfo(track,t)
    tracks[t].groups=groups
  end
  local axis=p:getTimeAxis()
  local duration=p:getDuration()
  local marks=timeline(axis)
  local current
  pcall(function()
    local r=SV:getMainEditor():getCurrentGroup()
    if not r or r:isInstrumental() then return end
    local ti,gi=r:getParent():getIndexInParent(),r:getIndexInParent()
    local uuid=r:getTarget():getUUID()
    if tracks[ti].groups[gi].uuid==uuid then current={track=ti,group=gi,uuid=uuid} end
  end)
  return {filename=path,version=SV:getHostInfo().hostVersion,quarter=SV.QUARTER,
          tracks=tracks,active_group=current,poll_ms=POLL_MS,bridge_version=VERSION,
          duration_blick=duration,duration_seconds=axis:getSecondsFromBlick(duration),
          playback=playbackInfo(axis),tempos=marks.tempos,meters=marks.meters}
end
local function noteInfo(n,i)
  local v=n:getAttributes().dF0VbrMod
  return {note=i,pitch=n:getPitch(),lyrics=n:getLyrics(),onset=n:getOnset(),
          duration=n:getDuration(),vibrato=finite(v) and v or 1.0,
          phonemes=n:getPhonemes(),language=n:getLanguageOverride()}
end


local MAXTIME=9007199254740991
local function integer(v,low,high,key)
  return math.tointeger(number(v,low,high,key,true))
end
local function textValue(v)
  local n=v and utf8.len(v)
  check(n and n>=1 and n<=64 and not v:find("%c"),"Invalid text")
  return v
end
local function batchSize(q)
  return integer(q.count,1,128,"count")
end
local function groupAt(p,tidx,gidx)
  local track=p:getTrack(integer(tidx,1,p:getNumTracks(),"track"))
  local ref=track:getGroupReference(integer(gidx,1,track:getNumGroups(),"group"))
  check(not ref:isInstrumental(),"Cannot edit a backing audio track")
  return track,ref,ref:getTarget()
end

-- Only inspect named API members. Never invoke a guessed method or caller-provided name.
local function memberType(obj,name)
  local ok,kind=pcall(function() return type(obj[name]) end)
  return ok and kind or "unknown"
end
local function exposes(obj,names)
  local methods={}
  for name in names:gmatch("%S+") do
    -- The Studio Lua bindings may expose C++ methods as callable userdata.
    local kind=memberType(obj,name)
    methods[name]=kind=="function" or kind=="userdata" or kind=="table"
  end
  return methods
end
local function capabilities(p)
  local voice="getVoice setVoice getSinger setSinger getVoiceDatabase setVoiceDatabase getDatabase setDatabase "..
              "getSingerName getDatabaseName getDatabaseVersion getVoiceName getVoiceVersion getVocalModes"
  local files="save saveAs saveProject saveProjectAs openProject newProject exportAudio render renderAudio exportWav"
  local result={version=SV:getHostInfo().hostVersion,bridge_version=VERSION,
    method_types={getProject=memberType(SV,"getProject"),getTrack=memberType(p,"getTrack"),
                  missing=memberType(SV,"__mcp_nonexistent__"),missing_project=memberType(p,"__mcp_nonexistent__")},
    SV=exposes(SV,files.." getProject getPlayback getVoiceDatabases getAvailableVoices getRenderPanel getPhonemesForGroup getComputedPitchForGroup"),
    project=exposes(p,files.." getFileName getTimeAxis removeTrack"),
    playback=exposes(SV:getPlayback(),"getStatus getPlayhead play pause stop seek loop"),
    timeline=exposes(p:getTimeAxis(),"addTempoMark removeTempoMark addMeasureMark removeMeasureMark")}
  for i=1,p:getNumTracks() do
    local track=p:getTrack(i)
    result.track=exposes(track,voice.." getMixer setName render isBounced setBounced")
    for j=1,track:getNumGroups() do
      local r=track:getGroupReference(j)
      if not r:isInstrumental() then
        result.group_reference=exposes(r,voice)
        result.voice_fields={}
        for key in pairs(r:getVoice()) do result.voice_fields[#result.voice_fields+1]=key end
        table.sort(result.voice_fields)
        local g=r:getTarget()
        if g:getNumNotes()>0 then
          result.note=exposes(g:getNote(1),"getLanguageOverride setLanguageOverride getPhonemes setPhonemes")
          return result
        end
      end
    end
  end
  return result
end
local function beatPosition(beat)
  return math.floor(number(beat,0,1000000,"beat")*SV.QUARTER+0.5)
end
local function transport(p,q)
  local axis,ctl=p:getTimeAxis(),SV:getPlayback()
  local start,ending
  if q.note then
    check(not q.seconds and not q.beat,"Use only one seek target")
    local _,r,g=groupAt(p,q.track,q.group)
    check(not q.uuid or q.uuid==g:getUUID(),"Group changed; call status")
    local n=g:getNote(integer(q.note,1,g:getNumNotes(),"note"))
    local b=r:getTimeOffset()+n:getOnset()
    check(b>=0,"Note is before project start")
    start=axis:getSecondsFromBlick(b)
    if q.action=="loop" and not q.end_seconds and not q.end_beat then
      ending=axis:getSecondsFromBlick(b+n:getDuration())
    end
  elseif q.seconds then
    check(not q.beat,"Use seconds or beat")
    start=number(q.seconds,0,86400,"seconds")
  elseif q.beat then start=axis:getSecondsFromBlick(beatPosition(q.beat)) end
  if q.action=="loop" then
    check(not q.end_seconds or not q.end_beat,"Use end_seconds or end_beat")
    if q.end_seconds then ending=number(q.end_seconds,0,86400,"end_seconds")
    elseif q.end_beat then ending=axis:getSecondsFromBlick(beatPosition(q.end_beat)) end
    check(start and ending and ending>start,"Need a positive loop range")
    ctl:loop(start,ending)
  elseif q.action=="play" then
    if start then ctl:seek(start) end
    ctl:play()
  elseif q.action=="seek" then ctl:seek(check(start,"Missing seek target"))
  elseif q.action=="pause" then ctl:pause()
  elseif q.action=="stop" then ctl:stop()
  else check(q.action=="status","Invalid transport action") end
  local result=playbackInfo(axis)
  result.action=q.action
  result.target_seconds=start
  result.end_seconds=ending
  return result
end
local function changeMark(p,q)
  local axis=p:getTimeAxis()
  local remove=q.remove=="1"
  if q.op=="set_tempo" then
    local b=beatPosition(q.beat)
    if remove then
      check(b>0 and axis:getTempoMarkAt(b).position==b,"Missing or initial tempo mark")
      p:newUndoRecord()
      check(axis:removeTempoMark(b),"Could not remove tempo mark")
    else
      local bpm=number(q.bpm,20,400,"bpm")
      p:newUndoRecord()
      axis:addTempoMark(b,bpm)
    end
  else
    local base=axis:getMeasureAt(0)
    local measure=integer(q.measure,1,100000,"measure")+base-1
    if remove then
      check(measure>base and axis:getMeasureMarkAt(measure).position==measure,"Missing or initial meter mark")
      p:newUndoRecord()
      check(axis:removeMeasureMark(measure),"Could not remove meter mark")
    else
      local n=integer(q.numerator,1,32,"numerator")
      local d=integer(q.denominator,1,32,"denominator")
      check(d==1 or d==2 or d==4 or d==8 or d==16 or d==32,"Invalid denominator")
      p:newUndoRecord()
      axis:addMeasureMark(measure,n,d)
    end
  end
  return timeline(axis)
end
local function changeTrack(p,q)
  local index=integer(q.track,1,p:getNumTracks(),"track")
  local track=p:getTrack(index)
  local before=mixerInfo(track,index)
  check(not q.expected_name or q.expected_name==before.name,"Track name changed; call status")
  if q.op=="remove_track" then
    check(q.expected_name==before.name and #q.expected_name>0,"Confirm track name")
    check(p:getNumTracks()>1,"Cannot remove the last track")
    p:newUndoRecord()
    p:removeTrack(index)
    return {removed=before,total=p:getNumTracks()}
  end
  local m=track:getMixer()
  check(q.name or q.pan or q.gain_db or q.muted or q.solo or q.bounced,"No track changes")
  if q.name then check(textValue(q.name):find("%S"),"Blank name") end
  if q.pan then q.pan=number(q.pan,-1,1,"pan") end
  if q.gain_db then q.gain_db=number(q.gain_db,-24,24,"gain_db") end
  if q.muted then integer(q.muted,0,1,"muted") end
  if q.solo then integer(q.solo,0,1,"solo") end
  if q.bounced then integer(q.bounced,0,1,"bounced") end
  p:newUndoRecord()
  if q.name then track:setName(q.name) end
  if q.pan then m:setPan(q.pan) end
  if q.gain_db then m:setGainDecibel(q.gain_db) end
  if q.muted then m:setMuted(q.muted=="1") end
  if q.solo then m:setSolo(q.solo=="1") end
  if q.bounced then track:setBounced(q.bounced=="1") end
  return {before=before,after=mixerInfo(track,index)}
end
local function pronunciation(p,q,g)
  local i=integer(q.note,1,g:getNumNotes(),"note")
  local n=g:getNote(i)
  local before=noteInfo(n,i)
  check(not q.expected_lyrics or q.expected_lyrics==before.lyrics,"Lyrics changed; read notes again")
  check(q.language or q.phonemes,"Missing pronunciation override")
  if q.language then
    local langs={[""]=true,mandarin=true,english=true,japanese=true,cantonese=true}
    check(langs[q.language],"Unsupported language")
  end
  if q.phonemes and q.phonemes~="" then textValue(q.phonemes) end
  p:newUndoRecord()
  if q.language then n:setLanguageOverride(q.language) end
  if q.phonemes then n:setPhonemes(q.phonemes) end
  return {before=before,after=noteInfo(n,i)}
end
-- Some Studio 2 versions omit documented parameters or silently ignore setVoice fields.
-- Confirm requested values and preserve previous mode names/axes on a detached clone.
local function verifyVoice(actual,current,changes,phase)
  local function same(key,got,wanted)
    check(finite(got) and math.abs(got-wanted)<=0.0001,
          phase..": voice field was not retained: "..key)
  end
  for key,wanted in pairs(changes) do
    if key~="vocalModeParams" then same(key,actual[key],wanted) end
  end
  for key,old in pairs(current) do
    if not changes[key] and finite(old) then same(key,actual[key],old) end
  end
  local expected=changes.vocalModeParams or current.vocalModeParams or {}
  for name,mode in pairs(expected) do
    local retained=(actual.vocalModeParams or {})[name]
    check(retained,phase..": missing vocal mode "..name)
    for _,key in ipairs(MODE_FIELDS) do
      if finite(mode[key]) then same(name.."."..key,retained[key],mode[key]) end
    end
  end
end
local function voiceSettings(p,q,ref)
  local current=ref:getVoice()
  local before=voiceInfo(current)
  if q.action=="read" then return before end
  check(q.action=="write","Invalid voice settings action")
  local changes={}
  for field,key in pairs(VOICE_FIELDS) do
    if q[field] then
      local range=RANGES[field] or {-800,800}
      changes[key]=number(q[field],range[1],range[2],field)
    end
  end
  if q.singers then
    check(finite(current.singers),"Host does not expose unison singers")
    changes.singers=integer(q.singers,1,16,"singers")
  end
  if q.mode then
    check(textValue(q.mode):find("%S"),"Blank mode")
    check(q.pitch or q.timbre or q.pronunciation,"Specify at least one mode parameter")
    local modes={}
    for name,mode in pairs(current.vocalModeParams or {}) do modes[name]=mode end
    local previous=modes[q.mode] or {}
    local values={}
    -- Send all three amounts so a partial adjustment preserves the other dimensions.
    for _,key in ipairs(MODE_FIELDS) do
      values[key]=number(q[key] or previous[key] or 0,0,150,key)
    end
    modes[q.mode]=values
    changes.vocalModeParams=modes
  else check(not (q.pitch or q.timbre or q.pronunciation),"Missing vocal mode name") end
  check(next(changes),"Missing voice settings")
  local probe=ref:clone()
  probe:setVoice(changes)
  verifyVoice(probe:getVoice(),current,changes,"Clone check failed; live project unchanged")
  p:newUndoRecord()
  ref:setVoice(changes)
  local after=ref:getVoice()
  verifyVoice(after,current,changes,"Readback failed; check the project before retrying")
  return {before=before,after=voiceInfo(after)}
end
-- A Studio 2 track has a main group for its default voice, plus library groups.
-- Clone the source track, never delete notes via a cloned library reference.
local function createTrack(p,q)
  local name=textValue(q.name)
  local gain=number(q.gain_db or 0,-24,6,"gain_db")
  local pan=number(q.pan or 0,-1,1,"pan")
  local t,voice
  if q.source_track or q.source_group then
    local src,ref=groupAt(p,q.source_track,q.source_group)
    check(not src:getGroupReference(1):isInstrumental(),"Use a vocal source track")
    voice=ref:getVoice()
    t=src:clone()
    for j=t:getNumGroups(),2,-1 do t:removeGroupReference(j) end
    local main=t:getGroupReference(1):getTarget()
    if main:getNumNotes()>0 then
      check(main:getUUID()~=src:getGroupReference(1):getTarget():getUUID(),"Source has shared main notes")
      for j=main:getNumNotes(),1,-1 do main:removeNote(j) end
    end
  else
    t=SV:create("Track")
  end
  t:setName(name)
  t:setDisplayColor("ff4e9acc")
  local mixer=t:getMixer()
  mixer:setGainDecibel(gain)
  mixer:setPan(pan)
  mixer:setMuted(false)
  mixer:setSolo(false)
  local g=SV:create("NoteGroup")
  g:setName(name)
  local length=math.max(SV.QUARTER*4,p:getDuration())
  p:newUndoRecord()
  p:addNoteGroup(g)
  local ref=SV:create("NoteGroupReference",g)
  ref:setTimeOffset(0)
  ref:setTimeRange(0,length)
  if voice and next(voice) then ref:setVoice(voice) end
  ref:setScriptData("synthv_mcp_fit",true)
  t:addGroupReference(ref)
  local ti=p:addTrack(t)
  local actual=p:getTrack(ti)
  local ri=actual:getNumGroups()
  local group=actual:getGroupReference(ri):getTarget()
  return {track=ti,group=ri,uuid=group:getUUID(),name=actual:getName(),notes=group:getNumNotes(),
          gain_db=actual:getMixer():getGainDecibel(),pan=actual:getMixer():getPan()}
end

-- Only adjust the bounds of references created by this bridge.
local function fit(ref,g)
  if ref:isMain() or not ref:hasScriptData("synthv_mcp_fit") then return end
  local k=g:getNumNotes()
  if k==0 then return end
  local begin=g:getNote(1):getOnset()
  local ending=g:getNote(k):getEnd()
  local q=SV.QUARTER
  local left=math.floor(begin/q)*q
  local right=math.ceil(ending/q)*q
  ref:setTimeRange(left+ref:getTimeOffset(),math.max(right-left,1))
end
local function crossCheck(track,ref,items)
  local shift=ref:getTimeOffset()
  for j=1,track:getNumGroups() do
    if j~=ref:getIndexInParent() then
      local other=track:getGroupReference(j)
      if not other:isInstrumental() and not other:isMuted() then
        local grp=other:getTarget()
        local offset=other:getTimeOffset()-shift
        local idx=1
        for k=1,grp:getNumNotes() do
          local n=grp:getNote(k)
          local a=n:getOnset()+offset
          while items[idx] and items[idx].ending<=a do idx=idx+1 end
          if not items[idx] then break end
          check(items[idx].onset>=n:getEnd()+offset,"Time overlaps group "..j.." note "..k)
        end
      end
    end
  end
end
local function edit(p,q,track,ref,g,i)
  local n=g:getNote(i)
  local before=noteInfo(n,i)
  check(q.lyrics or q.pitch or q.vibrato or q.onset or q.duration,"Empty edit")
  if q.pitch then q.pitch=integer(q.pitch,0,127,"pitch") end
  if q.vibrato then q.vibrato=number(q.vibrato,0,2,"vibrato") end
  if q.lyrics then textValue(q.lyrics) end
  check(not q.expected_pitch or tonumber(q.expected_pitch)==before.pitch,"Pitch changed; read notes again")
  check(not q.expected_lyrics or q.expected_lyrics==before.lyrics,"Lyrics changed; read notes again")
  check(not q.expected_duration or tonumber(q.expected_duration)==before.duration,"Duration changed; read notes again")
  check(not q.expected_onset or tonumber(q.expected_onset)==before.onset,"Onset changed; read notes again")
  local start=integer(q.onset or before.onset,0,MAXTIME,"onset")
  local duration=integer(q.duration or before.duration,1,MAXTIME-start,"duration")
  if q.onset or q.duration then
    check(i==1 or g:getNote(i-1):getEnd()<=start,"Earlier note would overlap or change order")
    check(i==g:getNumNotes() or start+duration<=g:getNote(i+1):getOnset(),"Later note would overlap or change order")
    crossCheck(track,ref,{{onset=start,ending=start+duration}})
  end
  p:newUndoRecord()
  if q.onset or q.duration then n:setTimeRange(start,duration) fit(ref,g) end
  if q.lyrics then n:setLyrics(q.lyrics) end
  if q.pitch then n:setPitch(q.pitch) end
  if q.vibrato then n:setAttributes({dF0VbrMod=q.vibrato}) end
  return {before=before,after=noteInfo(n,i)}
end

local function addNotes(p,q,track,ref,g)
  local rows={}
  local last,j,total=0,1,g:getNumNotes()
  for k=1,batchSize(q) do
    local a=integer(q["onset_"..k],0,MAXTIME,"onset")
    local d=integer(q["duration_"..k],1,MAXTIME-a,"duration")
    check(a>=last,"Notes out of order or overlapping")
    while j<=total and g:getNote(j):getEnd()<=a do j=j+1 end
    check(j>total or a+d<=g:getNote(j):getOnset(),"Overlap with existing note "..j)
    local n=SV:create("Note")
    n:setTimeRange(a,d)
    n:setPitch(integer(q["pitch_"..k],0,127,"pitch"))
    n:setLyrics(textValue(q["lyrics_"..k]))
    local vib=q["vibrato_"..k]
    if vib then n:setAttributes({dF0VbrMod=number(vib,0,2,"vibrato")}) end
    rows[k]={n=n,onset=a,ending=a+d}
    last=a+d
  end
  crossCheck(track,ref,rows)
  local indices={}
  p:newUndoRecord()
  for k,row in ipairs(rows) do indices[k]=g:addNote(row.n) end
  fit(ref,g)
  return {added=#rows,indices=indices,total=g:getNumNotes(),uuid=g:getUUID()}
end
local function deleteNotes(p,q,ref,g)
  local total=g:getNumNotes()
  check(tonumber(q.expected_total)==total,"Note count changed; read notes again")
  local indices,seen={},{}
  for k=1,batchSize(q) do
    local i=integer(q["note_"..k],1,total,"note")
    check(not seen[i],"Duplicate index")
    indices[k],seen[i]=i,true
  end
  table.sort(indices)
  local before={}
  for k,i in ipairs(indices) do before[k]=noteInfo(g:getNote(i),i) end
  p:newUndoRecord()
  for j=#indices,1,-1 do g:removeNote(indices[j]) end
  fit(ref,g)
  return {deleted=#indices,before=before,total=g:getNumNotes()}
end
local function setLyrics(p,q,g)
  local start=integer(q.start,1,g:getNumNotes(),"start")
  local size=batchSize(q)
  check(start+size-1<=g:getNumNotes(),"Lyrics exceed note count")
  local before,after={},{}
  for k=1,size do
    before[k]=g:getNote(start+k-1):getLyrics()
    after[k]=textValue(q["lyrics_"..k])
  end
  p:newUndoRecord()
  for k,v in ipairs(after) do g:getNote(start+k-1):setLyrics(v) end
  return {start=start,changed=size,before=before,after=after}
end

local function point(a,b)
  local v=a:get(b)
  for _,pt in ipairs(a:getPoints(b-1,b+1)) do
    if pt[1]==b then return {exists=true,value=pt[2]} end
  end
  return {exists=false,value=v}
end


local function automation(p,q,g)
  local batch=q.op=="set_points"
  local plan,result,seen={},{},{}
  local count=batch and batchSize(q) or 1
  for k=1,count do
    local s=batch and "_"..k or ""
    local i=integer(q["note"..s],1,g:getNumNotes(),"note")
    local n=g:getNote(i)
    local param=q["param"..s]
    local range=check(RANGES[param],"Unsupported parameter")
    local b=n:getOnset()+integer(q["offset"..s] or 0,0,n:getDuration(),"offset")
    local a=g:getParameter(param)
    local before=point(a,b)
    if q.op=="get_point" then
      before.position=b
      before.param=param
      return before
    end
    local key=param..":"..string.format("%.0f",b)
    check(not seen[key],"Duplicated absolute control point")
    seen[key]=true
    local del=q["remove"..s]=="1"
    local val=q["value"..s]
    if del then check(not val,"Specify value or remove, not both")
    else val=number(val,range[1],range[2],param) end
    plan[k]={a=a,b=b,v=val,remove=del}
    result[k]={param=param,note=i,position=b,before=before}
  end
  p:newUndoRecord()
  for k,t in ipairs(plan) do
    if t.remove then
      if result[k].before.exists then t.a:remove(t.b) end
    else
      t.a:add(t.b,t.v)
    end
  end
  for k,t in ipairs(plan) do result[k].after=point(t.a,t.b) end
  if not batch then return result[1] end
  return {count=count,points=result}
end
local function curve(p,q,g)
  local range=check(RANGES[q.param],"Unsupported parameter")
  local a=g:getParameter(q.param)
  local points={}
  if q.action=="read" then
    local first=integer(q.start or 0,0,MAXTIME,"start")
    local last=integer(q["end"] or MAXTIME,first,MAXTIME,"end")
    local limit=integer(q.limit or 128,1,512,"limit")
    local nextStart
    for _,pt in ipairs(a:getPoints(first-1,last+1)) do
      if pt[1]>=first and pt[1]<=last then
        if #points>=limit then nextStart=pt[1] break end
        points[#points+1]={position=pt[1],value=pt[2]}
      end
    end
    return {param=q.param,points=points,next_start=nextStart,uuid=g:getUUID()}
  end
  check(q.action=="write","Unknown curve action")
  local seen={}
  for i=1,batchSize(q) do
    local b=integer(q["position_"..i],0,MAXTIME,"position")
    check(not seen[b],"Duplicate control point")
    seen[b]=true
    local del=q["remove_"..i]=="1"
    local v=q["value_"..i]
    if del then check(not v,"Use value or remove, not both")
    else v=number(v,range[1],range[2],q.param) end
    points[i]={position=b,value=v,remove=del,before=point(a,b)}
  end
  p:newUndoRecord()
  for _,pt in ipairs(points) do
    if pt.remove then
      if pt.before.exists then a:remove(pt.position) end
    else a:add(pt.position,pt.value) end
  end
  for _,pt in ipairs(points) do pt.after=point(a,pt.position) end
  return {param=q.param,points=points,uuid=g:getUUID()}
end
local function computedPitch(q,ref,g)
  local first=integer(q.start or 0,0,MAXTIME,"start")
  local step=integer(q.interval or 7350000,1,MAXTIME,"interval")
  local n=integer(q.frames or 96,1,1024,"frames")
  local absolute=first+ref:getTimeOffset()
  check(absolute>=0 and absolute<=MAXTIME and (n-1)<=((MAXTIME-absolute)/step),
        "Pitch query outside supported time range")
  local ok,values=pcall(function() return SV:getComputedPitchForGroup(ref,absolute,step,n) end)
  check(ok and type(values)=="table","Computed pitch unavailable in this editor or group")
  local out={uuid=g:getUUID(),unit="midi",start=first,absolute_start=absolute,
             interval=step,frames=n,ready=next(values)~=nil,values={},nonzero_frames=0,zero_frames=0,missing_frames=0}
  if out.ready then
    for i=1,n do
      if finite(values[i]) then
        out.values[i]=values[i]
        -- Studio 2.3.1 can return zero in rests. Preserve this raw value:
        -- zero can also be a real MIDI pitch. Do not assert voicing here.
        if values[i]==0 then out.zero_frames=out.zero_frames+1
        else out.nonzero_frames=out.nonzero_frames+1 end
      else
        out.values[i]=NULL
        out.missing_frames=out.missing_frames+1
      end
    end
  end
  return out
end
local function projectAnchor(p)
  local ok,id=pcall(function() return p:getTrack(1):getGroupReference(1):getTarget():getUUID() end)
  if ok then return id end
end
local function dispatch(q)
  local p=SV:getProject()
  local filename=p and p:getFileName()
  local first=p and projectAnchor(p)
  if filename~=path or first~=anchor then
    path,anchor,session=filename,first,nil
  end
  check(filename and #filename>0,"Save this project first, then call status")
  if q.op=="status" then
    local info=status(p)
    session=session or newToken()
    return info
  end
  check(session,"Project changed; call status and verify the filename")
  if q.op=="capabilities" then
    check(not q.project or q.project==session,"Project token mismatch; call status")
    return capabilities(p)
  end
  local reading=q.op=="notes" or q.op=="get_point" or
    (q.op=="transport" and q.action=="status") or
    ((q.op=="curve" or q.op=="voice_settings") and q.action=="read")
  check(q.project==session or (not q.project and reading),"Project token mismatch; call status")
  if q.op=="stop" then return {stopped=true} end
  if q.op=="transport" then return transport(p,q) end
  if q.op=="set_tempo" or q.op=="set_meter" then return changeMark(p,q) end
  if q.op=="mix_track" or q.op=="remove_track" then return changeTrack(p,q) end
  if q.op=="create_track" then return createTrack(p,q) end
  local track,ref,g=groupAt(p,q.track,q.group)
  check(not q.uuid or q.uuid==g:getUUID(),"Group changed; call status")
  local total=g:getNumNotes()
  if q.op=="computed_pitch" then return computedPitch(q,ref,g) end
  if q.op=="notes" then
    local start=integer(q.start or 1,1,total+1,"start")
    local limit=integer(q.limit or 32,1,100,"limit")
    local notes={}
    local ok,phones=pcall(function() return SV:getPhonemesForGroup(ref) end)
    for i=start,math.min(total,start+limit-1) do
      local info=noteInfo(g:getNote(i),i)
      if ok and phones then info.computed_phonemes=phones[i] end
      notes[#notes+1]=info
    end
    return {notes=notes,total=total,timeOffset=ref:getTimeOffset(),pitchOffset=ref:getPitchOffset(),uuid=g:getUUID()}
  end
  if q.op=="edit_note" then return edit(p,q,track,ref,g,integer(q.note,1,total,"note")) end
  if q.op=="add_notes" then return addNotes(p,q,track,ref,g) end
  if q.op=="delete_notes" then return deleteNotes(p,q,ref,g) end
  if q.op=="set_lyrics" then return setLyrics(p,q,g) end
  if q.op=="pronunciation" then return pronunciation(p,q,g) end
  if q.op=="voice_settings" then return voiceSettings(p,q,ref) end
  if q.op=="curve" then return curve(p,q,g) end
  check(q.op=="get_point" or q.op=="set_point" or q.op=="set_points","Unknown operation")
  return automation(p,q,g)
end


local function disconnect(text)
  owner,session=nil,nil
  message:setValue(text or "未连接")
  startButton:setEnabled(true)
  stopButton:setEnabled(false)
end
local labels={computed_pitch="计算音高",status="工程",notes="音符",edit_note="修改音符",get_point="读取参数",set_point="调整参数",
  transport="播放控制",set_tempo="曲速",set_meter="拍号",mix_track="音轨设置",remove_track="移除音轨",
  pronunciation="发音",curve="参数曲线",capabilities="接口检查",voice_settings="歌声参数",
  create_track="新建音轨",add_notes="加入音符",delete_notes="删除音符",set_lyrics="批量填词",set_points="批量调参"}
local function respond(q)
  local ok,r=pcall(dispatch,q)
  if not ok then r={error=tostring(r)} end
  r.id=q.id
  r.ok=ok
  r.channel=channel
  r.bridge_version=VERSION
  if ok then r.project=session end
  write(q.id..".json",json(r))
  count=count+1
  if ok and q.op=="stop" then disconnect() return end
  message:setValue((ok and "已连接" or "已拒绝").."  ·  "..(labels[q.op] or "请求").."  "..count)
end
local function tick()
  local data=read("request."..channel..".txt",131072)
  if not data then return end
  local q=parse(data)
  if not q or lastId==q.id or q.channel~=channel or q.bridge_version~=VERSION then return end
  lastId=q.id
  if not tonumber(q.expires) or math.abs(tonumber(q.expires)-os.time())>5
    or tonumber(q.expires)<os.time() then return end
  respond(q)
end
local function poll(token)
  if owner~=token then return end
  local ok=pcall(tick)
  if not ok then
    disconnect("I/O error · run doctor")
  elseif owner==token then
    SV:setTimeout(POLL_MS,function() poll(token) end)
  end
end
local function connect()
  local p=SV:getProject()
  path,anchor=p:getFileName(),projectAnchor(p)
  check(path and #path>0,"请先保存工程，再连接。")
  local matched=false
  for _,candidate in ipairs(PATHS) do
    ROOT=candidate
    if read(MARKER,8)=="v4" then matched=true break end
  end
  check(matched,"Cannot read MCP runtime. Run doctor, then reinstall with an ASCII SYNTHV_MCP_HOME if needed.")
  local key=newToken()
  owner=key
  session=key
  count=0
  message:setValue("已连接  ·  等待指令")
  startButton:setEnabled(false)
  stopButton:setEnabled(true)
  poll(key)
end

function getSidePanelSectionState()
  if not message then
    channel=newToken():sub(1,16)
    message=SV:create("WidgetValue")
    startButton=SV:create("WidgetValue")
    stopButton=SV:create("WidgetValue")
    message:setEnabled(false)
    disconnect()
    startButton:setValueChangeCallback(function()
      local ok,err=pcall(connect)
      if not ok then disconnect("Error / "..tostring(err)) end
    end)
    stopButton:setValueChangeCallback(function() disconnect() end)
  end
  return {title="SynthV MCP 4",rows={
    {type="Label",text="Local only / 本机控制 4.0"},
    {type="Container",columns={{type="TextBox",value=message,width=1.0}}},
    {type="Container",columns={{type="Button",text="Connect #"..channel,value=startButton,width=1.0}}},
    {type="Container",columns={{type="Button",text="Disconnect #"..channel,value=stopButton,width=1.0}}}
  }}
end
