-- Run once per target. Check what actually reached the client.
assert(game:GetService("RunService"):IsClient(), "Expected Play client")
local prices = { Compass = 10, Lantern = 25 }
local expected = assert(prices[sgfl.target], "Unknown catalog item")
local catalog = assert(game:GetService("ReplicatedStorage"):WaitForChild("Catalog", 10), "Catalog missing on client")
local item = assert(catalog:WaitForChild(sgfl.target, 10), "Item missing on client")
assert(item:GetAttribute("Price") == expected, "Unexpected price for " .. item.Name)
return item.Name .. " costs " .. expected
