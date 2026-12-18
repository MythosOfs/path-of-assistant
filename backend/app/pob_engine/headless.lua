-- Headless host for the user's installed Path of Building 2.
-- Stubs the SimpleGraphic API so PoB2's own calc modules run without a window,
-- never runs the updater, and never writes settings back into the install.

local callbackTable = { }
local mainObject
function runCallback(name, ...)
	if callbackTable[name] then return callbackTable[name](...)
	elseif mainObject and mainObject[name] then return mainObject[name](mainObject, ...) end
end
function SetCallback(name, func) callbackTable[name] = func end
function GetCallback(name) return callbackTable[name] end
function SetMainObject(obj) mainObject = obj end

local imageHandleClass = { }
imageHandleClass.__index = imageHandleClass
function NewImageHandle() return setmetatable({ }, imageHandleClass) end
function imageHandleClass:Load() self.valid = true end
function imageHandleClass:Unload() self.valid = false end
function imageHandleClass:IsValid() return self.valid end
function imageHandleClass:SetLoadingPriority() end
function imageHandleClass:ImageSize() return 1, 1 end

function RenderInit() end
function GetScreenSize() return 1920, 1080 end
function GetScreenScale() return 1 end
function GetDPIScaleOverridePercent() return 0 end
function SetDPIScaleOverridePercent() end
function SetClearColor() end
function SetDrawLayer() end
function SetViewport() end
function SetDrawColor() end
function DrawImage() end
function DrawImageQuad() end
function DrawString() end
function DrawStringWidth() return 1 end
function DrawStringCursorIndex() return 0 end
function StripEscapes(text) return text:gsub("%^%d", ""):gsub("%^x%x%x%x%x%x%x", "") end
function GetAsyncCount() return 0 end
function NewFileSearch() end
function SetWindowTitle() end
function GetCursorPos() return 0, 0 end
function SetCursorPos() end
function ShowCursor() end
function IsKeyDown() return false end
function Copy() end
function Paste() return "" end
function Deflate() return "" end
function Inflate() return "" end
function GetTime() return math.floor(os.clock() * 1000) end
function GetScriptPath() return "" end
function GetRuntimePath() return "" end
-- A throwaway user path so PoB2 never reads or writes the real Settings.xml
function GetUserPath() return POA_USER_PATH or "" end
function MakeDir() end
function RemoveDir() end
function SetWorkDir() end
function GetWorkDir() return "" end
function LaunchSubScript() end
function AbortSubScript() end
function IsSubScriptRunning() return false end
function GetSubScript() end
function LoadModule(fileName, ...)
	if not fileName:match("%.lua") then fileName = fileName .. ".lua" end
	local func, err = loadfile(fileName)
	if func then return func(...) end
	error("LoadModule() error loading '" .. fileName .. "': " .. err)
end
function PCall(func, ...)
	local ret = { pcall(func, ...) }
	if ret[1] then table.remove(ret, 1) return nil, unpack(ret) end
	return ret[2]
end
function PLoadModule(fileName, ...)
	if not fileName:match("%.lua") then fileName = fileName .. ".lua" end
	local func, err = loadfile(fileName)
	if func then return PCall(func, ...) end
	error("PLoadModule() error loading '" .. fileName .. "': " .. err)
end
function ConPrintf() end

-- PoB2 sources start with a "#@ SimpleGraphic" marker line that SimpleGraphic's own loader drops;
-- newer LuaJIT builds on Linux reject it, so retry with the line blanked (line numbers stay intact).
local l_loadfile = loadfile
function loadfile(fileName)
	local func, err = l_loadfile(fileName)
	if func or not fileName then return func, err end
	local file = io.open(fileName, "rb")
	if not file then return func, err end
	local text = file:read("*a")
	file:close()
	if text:sub(1, 1) ~= "#" then return func, err end
	return loadstring((text:gsub("^#[^\n]*", "")), "@" .. fileName)
end
function dofile(fileName)
	local func, err = loadfile(fileName)
	if not func then error(err, 0) end
	return func()
end

-- Linux: real zlib (system libz via LuaJIT FFI) for PoB2's build-code Inflate/Deflate, and mkdir.
if jit and jit.os ~= "Windows" then
	local ok, ffi = pcall(require, "ffi")
	if ok then
		pcall(ffi.cdef, [[
			int compress2(uint8_t *dest, unsigned long *destLen, const uint8_t *source, unsigned long sourceLen, int level);
			int uncompress(uint8_t *dest, unsigned long *destLen, const uint8_t *source, unsigned long sourceLen);
			int mkdir(const char *path, unsigned int mode);
		]])
		local zok, z = pcall(ffi.load, "libz.so.1")
		if zok then
			-- PoB2 exchanges zlib streams (build codes), so compress2/uncompress match its format.
			function Deflate(data)
				local cap = ffi.new("unsigned long[1]", #data + math.floor(#data / 1000) + 64)
				local buf = ffi.new("uint8_t[?]", cap[0])
				if z.compress2(buf, cap, data, #data, 9) ~= 0 then return nil end
				return ffi.string(buf, cap[0])
			end
			function Inflate(data)
				local size = math.max(#data * 8, 65536)
				for _ = 1, 8 do
					local cap = ffi.new("unsigned long[1]", size)
					local buf = ffi.new("uint8_t[?]", size)
					local rc = z.uncompress(buf, cap, data, #data)
					if rc == 0 then return ffi.string(buf, cap[0]) end
					if rc ~= -5 then return nil end -- anything but Z_BUF_ERROR: corrupt input
					size = size * 4
				end
				return nil
			end
		end
		function MakeDir(path)
			if not path or path == "" then return end
			local built = path:sub(1, 1) == "/" and "/" or ""
			for part in path:gmatch("[^/]+") do
				built = built .. part .. "/"
				ffi.C.mkdir(built, 493)
			end
		end
	end
end
-- stdout is the JSON channel to the Python worker; keep it clean
print = function() end
function ConPrintTable() end
function ConExecute() end
function ConClear() end
function SpawnProcess() end
function OpenURL() end
function SetProfiling() end
function Restart() end
function Exit() end
function TakeScreenshot() end
function GetCloudProvider() return nil end

arg = arg or { }

local l_require = require
function require(name)
	if name == "lcurl.safe" or name == "lcurl" then return nil end
	return l_require(name)
end

-- PoB2 ships lua-utf8 as a Windows DLL only. Without it (Linux) fall back to a small pure-Lua stand-in
-- covering what the calc code uses; patterns run byte-wise, which is exact for the ASCII ones PoB2 passes.
if not pcall(l_require, "lua-utf8") then
	local function chars(s)
		local list = { }
		for ch in s:gmatch("[%z\1-\127\194-\244][\128-\191]*") do list[#list + 1] = ch end
		return list
	end
	local u = { }
	u.find, u.match, u.gmatch, u.gsub = string.find, string.match, string.gmatch, string.gsub
	u.format, u.lower, u.upper, u.rep, u.byte = string.format, string.lower, string.upper, string.rep, string.byte
	function u.len(s) return #chars(s) end
	function u.reverse(s)
		local list, out = chars(s), { }
		for i = #list, 1, -1 do out[#out + 1] = list[i] end
		return table.concat(out)
	end
	function u.sub(s, i, j)
		local list = chars(s)
		local n = #list
		i, j = i or 1, j or -1
		if i < 0 then i = math.max(n + i + 1, 1) elseif i == 0 then i = 1 end
		if j < 0 then j = n + j + 1 elseif j > n then j = n end
		return table.concat(list, "", i, j)
	end
	-- next(s, i, n): byte position n characters from byte position i (nil past either end)
	function u.next(s, i, n)
		i, n = i or 0, n or 1
		local step = n < 0 and -1 or 1
		for _ = 1, math.abs(n) do
			i = i + step
			if step > 0 then
				while i <= #s and s:byte(i) >= 128 and s:byte(i) < 192 do i = i + 1 end
			else
				while i >= 1 and s:byte(i) >= 128 and s:byte(i) < 192 do i = i - 1 end
			end
			if i < 1 or i > #s + 1 then return nil end
		end
		return i
	end
	package.preload["lua-utf8"] = function() return u end
end

dofile("Launch.lua")
-- Skip the update check: never touch the install
launch.CheckForUpdate = function() end
mainObject.continuousIntegrationMode = false
runCallback("OnInit")
runCallback("OnFrame")
if mainObject.promptMsg then error("PoB2 failed to start: " .. tostring(mainObject.promptMsg)) end
POA_BOOTED = true

-- ---------------------------------------------------------------------------
-- Path of Assistant API (called from pob_engine/worker.py)
-- ---------------------------------------------------------------------------
local json = l_require("dkjson")

local STAT_KEYS = {
	"FullDPS", "CombinedDPS", "TotalDPS", "AverageDamage",
	"Life", "EnergyShield", "Mana", "Spirit", "Armour", "Evasion",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
	"TotalEHP",
}

local function pickStats(output)
	local stats = { }
	if not output then return stats end
	for _, key in ipairs(STAT_KEYS) do
		local v = output[key]
		if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
			stats[key] = v
		end
	end
	return stats
end

local function currentBuild()
	return mainObject.main.modes["BUILD"]
end

function poa_load_build(xmlText)
	mainObject.main:SetMode("BUILD", false, "Path of Assistant", xmlText)
	runCallback("OnFrame")
	local build = currentBuild()
	if not build or not build.calcsTab or not build.calcsTab.mainOutput then
		return json.encode({ ok = false, error = "PoB2 could not calculate this build." })
	end
	return json.encode({ ok = true, stats = pickStats(build.calcsTab.mainOutput) })
end

function poa_compare(itemText)
	local build = currentBuild()
	if not build or not build.itemsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local itemsTab = build.itemsTab
	local item = new("Item"):Item((itemText:gsub("\r\n", "\n")))
	if not item.base then
		return json.encode({ ok = false, error = "PoB2 could not read this item." })
	end

	local calcFunc, calcBase = build.calcsTab:GetMiscCalculator()
	local useFullDPS = (calcBase and (calcBase.FullDPS or 0) > 0) or false
	local base = useFullDPS and calcFunc({ }, true) or calcBase
	local weaponSet = build.calcsTab.mainEnv and build.calcsTab.mainEnv.weaponSet or itemsTab.activeItemSet.weaponSet

	local slots = { }
	for slotName, slot in pairs(itemsTab.slots) do
		if itemsTab:IsItemValidForSlot(item, slotName) and not slot.inactive
			and (not slot.weaponSet or slot.weaponSet == weaponSet)
			and (slot.weaponSet or slot.shown()) then
			local selItem = itemsTab.items[slot.selItemId]
			local output = calcFunc({ repSlotName = slotName, repItem = item }, useFullDPS)
			slots[#slots + 1] = {
				slot = slotName,
				equipped = selItem and selItem.name or nil,
				stats = pickStats(output),
			}
		end
	end
	table.sort(slots, function(a, b) return a.slot < b.slot end)
	-- Mod lines PoB2 could not parse (shown red in PoB2): lets callers reject a bad translation
	local unsupported = { }
	for _, list in ipairs({ item.runeModLines, item.enchantModLines, item.implicitModLines, item.explicitModLines }) do
		for _, modLine in ipairs(list or { }) do
			if modLine.extra then
				unsupported[#unsupported + 1] = modLine.line
			end
		end
	end
	return json.encode({
		ok = true,
		item = item.name,
		unsupported = unsupported,
		dps_stat = useFullDPS and "FullDPS" or "CombinedDPS",
		base = pickStats(base),
		slots = slots,
	})
end
