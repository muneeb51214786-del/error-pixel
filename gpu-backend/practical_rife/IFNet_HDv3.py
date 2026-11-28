import torch
import torch.nn as nn
import torch.nn.functional as F
from .warplayer import warp

def conv(in_planes, out_planes, kernel_size=3, stride=1, padding=1, dilation=1):
    return nn.Sequential(nn.Conv2d(in_planes,out_planes,kernel_size=kernel_size,stride=stride,padding=padding,dilation=dilation,bias=True),nn.LeakyReLU(0.2,True))

class Head(nn.Module):
    def __init__(self):
        super().__init__()
        self.cnn0=nn.Conv2d(3,16,3,2,1)
        self.cnn1=nn.Conv2d(16,16,3,1,1)
        self.cnn2=nn.Conv2d(16,16,3,1,1)
        self.cnn3=nn.ConvTranspose2d(16,4,4,2,1)
        self.relu=nn.LeakyReLU(0.2,True)
    def forward(self,x,feat=False):
        x0=self.cnn0(x); x=self.relu(x0)
        x1=self.cnn1(x); x=self.relu(x1)
        x2=self.cnn2(x); x=self.relu(x2)
        x3=self.cnn3(x)
        return [x0,x1,x2,x3] if feat else x

class ResConv(nn.Module):
    def __init__(self,c,dilation=1):
        super().__init__()
        self.conv=nn.Conv2d(c,c,3,1,dilation,dilation=dilation,groups=1)
        self.beta=nn.Parameter(torch.ones((1,c,1,1)),requires_grad=True)
        self.relu=nn.LeakyReLU(0.2,True)
    def forward(self,x):
        return self.relu(self.conv(x)*self.beta+x)

class IFBlock(nn.Module):
    def __init__(self,in_planes,c=64):
        super().__init__()
        self.conv0=nn.Sequential(conv(in_planes,c//2,3,2,1),conv(c//2,c,3,2,1))
        self.convblock=nn.Sequential(*[ResConv(c) for _ in range(8)])
        self.lastconv=nn.Sequential(nn.ConvTranspose2d(c,4*13,4,2,1),nn.PixelShuffle(2))
    def forward(self,x,flow=None,scale=1):
        x=F.interpolate(x,scale_factor=1.0/scale,mode="bilinear",align_corners=False)
        if flow is not None:
            flow=F.interpolate(flow,scale_factor=1.0/scale,mode="bilinear",align_corners=False)/scale
            x=torch.cat((x,flow),1)
        feat=self.convblock(self.conv0(x))
        tmp=self.lastconv(feat)
        tmp=F.interpolate(tmp,scale_factor=scale,mode="bilinear",align_corners=False)
        return tmp[:,:4]*scale,tmp[:,4:5],tmp[:,5:]

class IFNet(nn.Module):
    def __init__(self):
        super().__init__()
        self.block0=IFBlock(15,c=192)
        self.block1=IFBlock(28,c=128)
        self.block2=IFBlock(28,c=96)
        self.block3=IFBlock(28,c=64)
        self.block4=IFBlock(28,c=24)
        self.encode=Head()
    def forward(self,x,timestep=0.5,scale_list=None,training=False,fastmode=True,ensemble=False):
        if scale_list is None: scale_list=[32,16,8,4,1]
        channel=x.shape[1]//2
        img0=x[:,:channel]; img1=x[:,channel:]
        if not torch.is_tensor(timestep):
            timestep=(x[:,:1].clone()*0+1)*timestep
        else:
            timestep=timestep.repeat(1,1,img0.shape[2],img0.shape[3])
        f0=self.encode(img0[:,:3]); f1=self.encode(img1[:,:3])
        # The Lite checkpoint's Head may emit half-resolution features. The
        # flow pyramid and warp path operate at input resolution, so align
        # encoder features before concatenation and warping.
        target_size=img0.shape[-2:]
        if f0.shape[-2:] != target_size:
            f0=F.interpolate(f0,size=target_size,mode="bilinear",align_corners=False)
        if f1.shape[-2:] != target_size:
            f1=F.interpolate(f1,size=target_size,mode="bilinear",align_corners=False)
        merged=[]; warped_img0=img0; warped_img1=img1
        flow=None; mask=None
        blocks=[self.block0,self.block1,self.block2,self.block3,self.block4]
        for i in range(5):
            if flow is None:
                flow,mask,feat=blocks[i](torch.cat((img0[:,:3],img1[:,:3],f0,f1,timestep),1),None,scale=scale_list[i])
            else:
                wf0=warp(f0,flow[:,:2]); wf1=warp(f1,flow[:,2:4])
                fd,m0,feat=blocks[i](torch.cat((warped_img0[:,:3],warped_img1[:,:3],wf0,wf1,timestep,mask,feat),1),flow,scale=scale_list[i])
                mask=m0; flow=flow+fd
            warped_img0=warp(img0,flow[:,:2]); warped_img1=warp(img1,flow[:,2:4])
            merged.append((warped_img0,warped_img1))
        mask=torch.sigmoid(mask)
        merged[4]=warped_img0*mask+warped_img1*(1-mask)
        return flow,mask,merged

class PracticalRIFE425:
    def __init__(self, checkpoint):
        self.device=torch.device("cuda")
        self.net=IFNet().to(self.device).eval()
        state=torch.load(str(checkpoint),map_location="cpu",weights_only=False)
        if isinstance(state,dict) and "state_dict" in state: state=state["state_dict"]
        if not isinstance(state,dict): raise RuntimeError("Unsupported RIFE checkpoint format")
        state={k.replace("module.","",1) if k.startswith("module.") else k:v for k,v in state.items()}
        incompatible=self.net.load_state_dict(state,strict=False)
        if incompatible.missing_keys:
            raise RuntimeError("RIFE checkpoint is missing model weights: "+", ".join(incompatible.missing_keys[:12]))
    @torch.inference_mode()
    def inference(self,img0,img1,timestep):
        joined=torch.cat((img0,img1),1)
        scales=[32.0,16.0,8.0,4.0,1.0]
        with torch.autocast(device_type="cuda",dtype=torch.float16):
            _,_,merged=self.net(joined,timestep=timestep,scale_list=scales,training=False,fastmode=True,ensemble=False)
        return merged[4].float()
