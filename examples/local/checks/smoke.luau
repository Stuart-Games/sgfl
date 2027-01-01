-- Server check for the catalog assembled from assets/Catalog.sgfl.
local run = game:GetService("RunService")
assert(run:IsStudio() and run:IsRunning() and run:IsServer(), "Expected Studio Play server")

local catalog = game:GetService("ReplicatedStorage"):FindFirstChild("Catalog")
assert(catalog and catalog:IsA("Folder"), "Missing catalog")
assert(#catalog:GetChildren() > 0, "Empty catalog")
for _, item in catalog:GetChildren() do
	local price = item:GetAttribute("Price")
	assert(type(price) == "number" and price >= 0, "Invalid price for " .. item.Name)
end
return "Server loaded the catalog"
