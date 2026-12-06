-- Farm snapshot of a Fusion comp: run with fuscript, no Fusion GUI needed.
--
--   fuscript -l lua snapshot.lua <in.comp> <out.comp | -> [target]
--
-- Lists every Saver (also inside groups/macros) as
--   SAVER<TAB>path<TAB>was_passthrough<TAB>selected<TAB>filename
-- and, when a target and an output path are given, writes a copy of the comp in
-- which ONLY the target Saver(s) render: the target (a Saver, or a group/macro
-- whose Savers all render) is switched on, every other Saver is passed through.
-- RR's Fusion job renders every enabled Saver of the comp it is given, so this
-- is what makes "render just this node on the farm" possible.
--
-- bmd.readfile/bmd.writefile round-trip a comp losslessly at the table level
-- (verified on a 124-tool production comp: 49877 values, 0 differences,
-- ordered() tables kept).
--
-- Exit: prints "WROTE <path>" on success, "ERR<TAB>reason" and exit 2 on failure.

local inp, outp, target = arg[1], arg[2], arg[3] or ""

local function fail(msg)
  print("ERR\t" .. msg)
  os.exit(2)
end

if not inp then fail("usage: snapshot.lua <in.comp> <out.comp|-> [target]") end
local comp = bmd.readfile(inp)
if type(comp) ~= "table" or type(comp.Tools) ~= "table" then
  fail("cannot read comp: " .. tostring(inp))
end

local function clip_name(tool)
  local clip = tool.Inputs and tool.Inputs.Clip
  local v = type(clip) == "table" and clip.Value or nil
  if type(v) == "table" and v.Filename then return v.Filename end
  return ""
end

local selected, target_seen = 0, false

local function walk(tools, prefix, in_target)
  for name, tool in pairs(tools) do
    if type(tool) == "table" then
      local path = prefix .. tostring(name)
      local hit = in_target or (target ~= "" and path == target)
      if path == target then target_seen = true end
      if tool.__ctor == "Saver" then
        local was = tool.PassThrough == true
        if target ~= "" then
          if hit then
            tool.PassThrough = nil
            selected = selected + 1
          else
            tool.PassThrough = true
          end
        end
        print(string.format("SAVER\t%s\t%s\t%s\t%s", path, tostring(was),
                            tostring(hit and target ~= ""), clip_name(tool)))
      elseif hit and tool.PassThrough then
        -- a passed-through group/macro would block its own Saver
        tool.PassThrough = nil
      end
      if type(tool.Tools) == "table" then
        walk(tool.Tools, path .. ".", hit)
      end
    end
  end
end

print("INFO\tversion\t" .. tostring(comp.Version or ""))
local rr = comp.RenderRange
if type(rr) == "table" and rr[1] and rr[2] then
  print(string.format("INFO\trange\t%d\t%d", rr[1], rr[2]))
end

walk(comp.Tools, "", false)

if target ~= "" and not target_seen then fail("no tool named '" .. target .. "' in the comp") end
if target ~= "" and selected == 0 then fail("'" .. target .. "' is not a Saver and holds none") end

if outp and outp ~= "-" then
  if target == "" then fail("refusing to write without a target") end
  if not bmd.writefile(outp, comp) then fail("write failed: " .. outp) end
  print("WROTE\t" .. outp)
end
