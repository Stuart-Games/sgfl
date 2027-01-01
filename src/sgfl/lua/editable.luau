-- Shared SGFL Edit helper. Inputs are read by Studio in a disposable place.
-- No project-specific paths or automatic scanning of a whole DataModel.
local A = game:GetService("AssetService")
local R = game:GetService("ReplicatedStorage")
local E = game:GetService("EncodingService")
local run = game:GetService("RunService")
assert(run:IsStudio() and not run:IsRunning() and game.PlaceId == 0 and game.GameId == 0, "Local Edit only")
local folder = Instance.new("ModuleScript")
folder.Name = "SGFLEditableAssets"
assert(not R:FindFirstChild(folder.Name), "Editable inputs already prepared")
local bytes = 0
local function save(key, data, size)
	local encoded = buffer.tostring(E:Base64Encode(E:CompressBuffer(data, Enum.CompressionAlgorithm.Zstd, 3)))
	bytes += #encoded
	local item = Instance.new("Folder")
	item.Name = key
	item:SetAttribute("Size", size)
	local count = 0
	for i = 1, #encoded, 150000 do
		count += 1
		local s = Instance.new("StringValue")
		s.Name = tostring(count)
		s.Value = encoded:sub(i, i + 149999)
		s.Parent = item
	end
	item:SetAttribute("Count", count)
	item.Parent = folder
end

-- Each attribute uses dense indices local to this snapshot. Preserve face
-- order, split normals and UV seams, including duplicate vertex positions.
local function geometry(m)
	local faces = m:GetFaces()
	local attrs = {
		{ Enum.MeshAttribute.Vertex, m:GetVertices(), 3 },
		{ Enum.MeshAttribute.Normal, m:GetNormals(), 3 },
		{ Enum.MeshAttribute.UV, m:GetUVs(), 2 },
	}
	local size = 4 + 3 * (4 + 6 * #faces)
	for _, attr in attrs do
		size += #attr[2] * attr[3] * 4
	end
	local data = buffer.create(size)
	buffer.writeu32(data, 0, #faces)
	local at = 4
	for _, attr in attrs do
		local ids, index = attr[2], {}
		assert(#ids <= 65535 and #ids > 0, "Unsupported mesh attribute count")
		buffer.writeu32(data, at, #ids)
		at += 4
		for i, v in m:BatchGetValues(ids) do
			index[ids[i]] = i
			buffer.writef32(data, at, v.X)
			buffer.writef32(data, at + 4, v.Y)
			if attr[3] == 3 then
				buffer.writef32(data, at + 8, v.Z)
			end
			at += attr[3] * 4
		end
		for _, corners in m:BatchGetFaceAttributes(attr[1], faces) do
			for j = 1, 3 do
				buffer.writeu16(data, at, index[corners[j]])
				at += 2
			end
		end
	end
	assert(at == size)
	return data
end

local jobs, seen = {}, {}
local meshes, images = 0, 0
local function collect(kind, content)
	assert(kind == "mesh" or kind == "image", "Expected mesh or image")
	local uri = assert(content.Uri, "Missing asset URI")
	assert(uri:match("^rbxassetid://%d+$"), uri)
	local key = kind .. uri
	if seen[key] then
		return
	end
	seen[key] = true
	table.insert(jobs, function()
		if kind == "mesh" then
			local m = assert(A:CreateEditableMeshAsync(content))
			local data = geometry(m)
			m:Destroy()
			save(key, data)
			meshes += 1
		else
			local img = assert(A:CreateEditableImageAsync(content))
			local size = img.Size
			local data = img:ReadPixelsBuffer(Vector2.zero, size)
			img:Destroy()
			save(key, data, size)
			images += 1
		end
	end)
end
local function install()
	assert(#jobs > 0, "No editable assets selected")
	local nextJob, running, failed = 0, 8, nil
	for _ = 1, running do
		task.spawn(function()
			while not failed and nextJob < #jobs do
				nextJob += 1
				local ok, err = pcall(jobs[nextJob])
				if not ok then
					failed = tostring(err)
				end
				task.wait()
			end
			running -= 1
		end)
	end
	while running > 0 do
		task.wait()
	end
	assert(not failed, failed)

	folder.Source = [==[
local A = game:GetService("AssetService")
local E = game:GetService("EncodingService")
local function load(key)
	local item = assert(script:WaitForChild(key, 10), "Missing editable input " .. key)
	local parts = {}
	for i = 1, item:GetAttribute("Count") do
		parts[i] = item:WaitForChild(tostring(i), 10).Value
	end
	local data =
		E:DecompressBuffer(E:Base64Decode(buffer.fromstring(table.concat(parts))), Enum.CompressionAlgorithm.Zstd)
	item:SetAttribute("Used", true)
	return data, item:GetAttribute("Size")
end
local function mesh(content)
	if not content.Uri then
		return A:CreateEditableMeshAsync(content)
	end
	local data = load("mesh" .. content.Uri)
	local m = A:CreateEditableMesh()
	if not m then
		return nil
	end
	local faces, count, at = nil, buffer.readu32(data, 0), 4
	for _, kind in { Enum.MeshAttribute.Vertex, Enum.MeshAttribute.Normal, Enum.MeshAttribute.UV } do
		local n = buffer.readu32(data, at)
		at += 4
		local values = table.create(n)
		for i = 1, n do
			local x, y = buffer.readf32(data, at), buffer.readf32(data, at + 4)
			at += 8
			if kind == Enum.MeshAttribute.UV then
				values[i] = Vector2.new(x, y)
			else
				values[i] = Vector3.new(x, y, buffer.readf32(data, at))
				at += 4
			end
		end
		local ids = m:BatchAdd(kind, values)
		local corners = table.create(count)
		for i = 1, count do
			corners[i] =
				{ ids[buffer.readu16(data, at)], ids[buffer.readu16(data, at + 2)], ids[buffer.readu16(data, at + 4)] }
			at += 6
		end
		if not faces then
			faces = m:BatchAdd(Enum.MeshAttribute.Face, corners)
		else
			m:BatchSetFaceAttributes(faces, corners)
		end
	end
	assert(buffer.len(data) == at)
	return m
end
local function image(uri)
	local pixels, size = load("image" .. uri)
	local im = A:CreateEditableImage({ Size = size })
	if im then
		im:WritePixelsBuffer(Vector2.zero, size, pixels)
	end
	return im
end
return { mesh = mesh, image = image }
]==]
	folder.Parent = R
	return string.format("Prepared %d meshes and %d images (%d bytes)", meshes, images, bytes)
end
return { collect = collect, install = install }
