import torch

backwarp_tenGrid = {}

def warp(tenInput, tenFlow):
    flow_device = tenFlow.device
    key = (str(flow_device), str(tenFlow.size()))
    if key not in backwarp_tenGrid:
        horizontal = torch.linspace(-1.0, 1.0, tenFlow.shape[3], device=flow_device).view(1,1,1,tenFlow.shape[3]).expand(tenFlow.shape[0],-1,tenFlow.shape[2],-1)
        vertical = torch.linspace(-1.0, 1.0, tenFlow.shape[2], device=flow_device).view(1,1,tenFlow.shape[2],1).expand(tenFlow.shape[0],-1,-1,tenFlow.shape[3])
        backwarp_tenGrid[key] = torch.cat([horizontal, vertical], 1)
    normalized = torch.cat([
        tenFlow[:,0:1] / ((tenInput.shape[3]-1.0)/2.0),
        tenFlow[:,1:2] / ((tenInput.shape[2]-1.0)/2.0)
    ], 1)
    grid = (backwarp_tenGrid[key] + normalized).permute(0,2,3,1)
    return torch.nn.functional.grid_sample(tenInput, grid, mode="bilinear", padding_mode="border", align_corners=True)
