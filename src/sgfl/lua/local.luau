-- Run the same generated apply script as an execution session, against a
-- disposable Rojo place. Python owns input selection and binary sidecar patching.
local fs = require("@lune/fs")
local luau = require("@lune/luau")
local process = require("@lune/process")
local roblox = require("@lune/roblox")
local serde = require("@lune/serde")
local task = require("@lune/task")

local dir = assert(process.args[1], "Missing build directory") .. "/"
local game = roblox.deserializePlace(fs.readFile(dir .. "base.rbxl"))
local workspace = game:GetService("Workspace")

-- Lune doesn't implement the engine's voxel copy/paste methods. Its DataModel
-- allows replacing the singleton outright, retaining the available voxel data.
local replacedTerrain = false
local function replaceTerrain(terrain)
	local existing = workspace:FindFirstChildOfClass("Terrain")
	if existing then
		existing:Destroy()
	end
	terrain.Parent = workspace
	replacedTerrain = true
end

local function mountModels()
	for _, mount in serde.decode("json", fs.readFile(dir .. "mounts.json")) do
		local path = mount.parent:split(".")
		local parent = game:GetService(path[1])
		for i = 2, #path do
			parent = assert(parent:FindFirstChild(path[i]), "Missing local mount parent " .. mount.parent)
		end
		local items = roblox.deserializeModel(fs.readFile(mount.file))
		assert(#items > 0, "Empty local model " .. mount.file)
		for _, item in items do
			assert(
				not parent:FindFirstChild(item.Name),
				"Local mount collision at " .. mount.parent .. "." .. item.Name
			)
			item.Parent = parent
		end
	end
end

-- Lune omits properties absent from the Rojo input. For a missing sidecar
-- chunk, Python needs the actual binary type (a number may be an enum, an
-- integer or a float). Leave unknown properties out instead of guessing.
local database = roblox.getReflectionDatabase()

-- Lune permits Instance.new for engine singletons. Applying that test here
-- would delete Rojo descendants under e.g. StarterPlayerScripts or create a
-- second copy of the same singleton when a text entry also describes it.
local function canCreate(className)
	local class = database:GetClass(className)
	return class ~= nil and not table.find(class.Tags, "NotCreatable")
end

local types = {}
-- Only these exact enum members have a verified wire value in Studio's
-- serialization. Unknown enum names and nonempty icons must still warn.
local zeroEnums = {
	["Workspace.ReplicationFrequency"] = "Enum.ReplicationMode.Automatic",
	["Workspace.ReplicationThroughput"] = "Enum.ReplicationMode.Automatic",
	["StarterGui.InteractionMode"] = "Enum.UIInteractionMode.AllowUserChoice",
	["Lighting.LightAttenuationMode"] = "Enum.LightAttenuationMode.Legacy",
}
local function deferProperty(inst, name, text, patches)
	local key = inst.ClassName .. "." .. name
	local value
	if zeroEnums[key] == text then
		value = 0
		types[key] = "Enum"
	elseif key == "Atmosphere.StartDistance" and tonumber(text) then
		value = tonumber(text)
		types[key] = "Float32"
	elseif key == "Workspace.ExplorerIconContent" and text == "Content()" then
		types[key] = "EmptyContent"
	else
		return false
	end
	table.insert(patches, { className = inst.ClassName, prop = name, value = value })
	return true
end

local function recordType(className, name)
	local class = database:GetClass(className)
	while class do
		local property = class.Properties[name]
		if property then
			types[className .. "." .. name] = property.Datatype
			return
		end
		class = class.Superclass and database:GetClass(class.Superclass)
	end
end

-- Give the interpreter and project hook Luau's standard libraries and Roblox
-- constructors, without adding Lune-specific globals such as require.
local env = {
	game = game,
	workspace = workspace,
	task = task,
	assert = assert,
	error = error,
	ipairs = ipairs,
	pairs = pairs,
	next = next,
	pcall = pcall,
	xpcall = xpcall,
	print = print,
	warn = warn,
	select = select,
	tonumber = tonumber,
	tostring = tostring,
	type = type,
	typeof = typeof,
	getmetatable = getmetatable,
	setmetatable = setmetatable,
	newproxy = newproxy,
	bit32 = bit32,
	buffer = buffer,
	coroutine = coroutine,
	math = math,
	string = string,
	table = table,
	utf8 = utf8,
	unpack = unpack,
}
for name, value in roblox do
	if name:match("^%u") then
		env[name] = value
	end
end

local apply = luau.load(fs.readFile(dir .. "apply.luau"), {
	debugName = "apply.luau",
	environment = env,
	injectGlobals = false,
})
local result = apply({ BinaryInput = buffer.fromstring(fs.readFile(dir .. "input.bin")) }, {
	HttpService = {
		JSONDecode = function(_, data)
			return serde.decode("json", data)
		end,
	},
	SerializationService = {
		DeserializeInstancesAsync = function(_, data)
			return roblox.deserializeModel(buffer.tostring(data))
		end,
	},
	replaceTerrain = replaceTerrain,
	deferProperty = deferProperty,
	mountModels = mountModels,
	canCreate = canCreate,
	types = types,
})
for _, pair in serde.decode("json", fs.readFile(dir .. "properties.json")) do
	recordType(pair[1], pair[2])
end
for _, prop in result.patchProps do
	recordType(prop.className, prop.prop)
end
result.types = types
result.replacedTerrain = replacedTerrain
for i, warning in result.warnings do
	-- Lune includes an entire traceback in each caught property error.
	result.warnings[i] = warning:gsub("\nstack traceback:.*", ""):gsub(":%.%.", ".")
end
fs.writeFile(dir .. "result.json", serde.encode("json", result))
fs.writeFile(dir .. "result.rbxl", roblox.serializePlace(game))
