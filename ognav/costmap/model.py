#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import torch
import torch.nn as nn
import torch.nn.functional as F

DINOV3_SAT_CONFIGS = {
    "facebook/dinov3-vitl16-pretrain-sat493m": {"feature_dim": 1024, "patch_size": 16},
    "facebook/dinov3-vit7b16-pretrain-sat493m": {"feature_dim": 4096, "patch_size": 16},
}
DEFAULT_DINO_MODEL = "facebook/dinov3-vitl16-pretrain-sat493m"


# -------------------------
# DINO feature extractor (unchanged; used only if not precomputing)
# -------------------------

class DINOv3SATFeatureExtractor(nn.Module):
    def __init__(self, model_name=DEFAULT_DINO_MODEL, freeze=True, patch_size=16, device="cuda"):
        super().__init__()
        from transformers import AutoImageProcessor, AutoModel

        print(f"Loading DINOv3-SAT model: {model_name}")
        self.processor = AutoImageProcessor.from_pretrained(model_name)
        # Pin the whole model to the requested GPU: "auto" would spread it over
        # GPUs or silently offload layers to the CPU when the GPU is short.
        self.model = AutoModel.from_pretrained(
            model_name, device_map={"": str(device)} if str(device).startswith("cuda") else None)

        self.model_name = model_name
        self.patch_size = patch_size

        if model_name in DINOV3_SAT_CONFIGS:
            self.feature_dim = DINOV3_SAT_CONFIGS[model_name]["feature_dim"]
        elif hasattr(self.model.config, "hidden_size"):
            self.feature_dim = self.model.config.hidden_size
        else:
            self.feature_dim = 1024

        print(f"DINOv3-SAT feature dim: {self.feature_dim}")
        print(f"DINOv3-SAT patch size: {self.patch_size}")

        if freeze:
            for p in self.model.parameters():
                p.requires_grad = False
            self.model.eval()
            print("DINOv3-SAT model frozen")

    def preprocess(self, images):
        inputs = self.processor(images=images, return_tensors="pt")
        return inputs.pixel_values.to(self.model.device)

    def forward(self, pixel_values):
        B, C, H, W = pixel_values.shape
        Ht = H // self.patch_size
        Wt = W // self.patch_size
        P = Ht * Wt

        with torch.no_grad():
            # NOTE: kept as-is from your file; if you ever use online extraction,
            # consider output_hidden_states=False and use last_hidden_state.
            outputs = self.model(pixel_values=pixel_values, output_hidden_states=True)
            toks = outputs.hidden_states[-1]

        _, N, Cout = toks.shape
        if N < P:
            raise RuntimeError(f"N={N} < P={P}; cannot extract patch grid.")

        patch_toks = toks[:, -P:, :]
        patch_features = patch_toks.permute(0, 2, 1).reshape(B, Cout, Ht, Wt)
        return patch_features.clone()

    def extract_features(self, images):
        return self.forward(self.preprocess(images))


# -------------------------
# Small building blocks
# -------------------------

class ConvBNAct(nn.Module):
    def __init__(self, in_ch, out_ch, k=3, s=1, p=None, act=True):
        super().__init__()
        if p is None:
            p = k // 2
        self.conv = nn.Conv2d(in_ch, out_ch, kernel_size=k, stride=s, padding=p, bias=False)
        self.bn = nn.BatchNorm2d(out_ch)
        self.act = nn.ReLU(inplace=True) if act else nn.Identity()

    def forward(self, x):
        return self.act(self.bn(self.conv(x)))


class UpsampleBlock(nn.Module):
    """
    Upsample by 2x (bilinear) then a conv block.
    """
    def __init__(self, ch):
        super().__init__()
        self.conv = ConvBNAct(ch, ch, k=3, s=1)

    def forward(self, x):
        x = F.interpolate(x, scale_factor=2.0, mode="bilinear", align_corners=False)
        return self.conv(x)


# -------------------------
# Encoders
# -------------------------

class LiDAREncoder(nn.Module):
    """
    Update: learnable per-input-channel scale (init favors intensity).
    Channels: [height, slope, intensity, osm]
    """
    def __init__(self, in_channels=4, out_channels=64, init_scales=(1.0, 1.0, 2.0, 1.0)):
        super().__init__()
        assert in_channels == 4, "This encoder assumes 4 LiDAR channels."
        init = torch.tensor(init_scales, dtype=torch.float32).view(1, 4, 1, 1)
        self.in_scale = nn.Parameter(init)  # learned

        self.encoder = nn.Sequential(
            nn.Conv2d(in_channels, 32, 5, padding=2),
            nn.BatchNorm2d(32),
            nn.ReLU(inplace=True),
            nn.Conv2d(32, 64, 3, padding=1),
            nn.BatchNorm2d(64),
            nn.ReLU(inplace=True),
            nn.Conv2d(64, out_channels, 3, padding=1),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
        )
        self.out_channels = out_channels

    def forward(self, x):
        x = x * self.in_scale
        return self.encoder(x)


class DINOv3FPNEncoder(nn.Module):
    """
    FPN-style encoder/decoder for DINO patch grid features.

    Input:  (B, dinodim, Ht, Wt) where Ht=H/patch, Wt=W/patch (e.g. 64x64 for 1024 @ p16)
    Output: (B, out_channels, target_h, target_w) where target is typically 256x256 (stride 4)
    """
    def __init__(self, in_channels=1024, fpn_dim=128, out_channels=64, n_down=3):
        """
        n_down=3 gives pyramid levels:
            c3: 64x64
            c4: 32x32
            c5: 16x16
            c6:  8x8
        """
        super().__init__()
        self.in_channels = in_channels
        self.fpn_dim = fpn_dim
        self.out_channels = out_channels
        self.n_down = int(n_down)

        # Project DINO channels to fpn_dim
        self.proj3 = ConvBNAct(in_channels, fpn_dim, k=1, s=1, p=0)

        # Downsample stages to build c4..c{3+n_down}
        downs = []
        for _ in range(self.n_down):
            downs.append(ConvBNAct(fpn_dim, fpn_dim, k=3, s=2))  # stride-2
        self.downs = nn.ModuleList(downs)

        # Lateral 1x1 convs (kept explicit; could be identity since channels fixed)
        self.lat3 = nn.Conv2d(fpn_dim, fpn_dim, kernel_size=1, bias=False)
        self.lats = nn.ModuleList([nn.Conv2d(fpn_dim, fpn_dim, kernel_size=1, bias=False) for _ in range(self.n_down)])

        # Smooth convs after top-down merges
        self.smooth3 = ConvBNAct(fpn_dim, fpn_dim, k=3, s=1)
        self.smooths = nn.ModuleList([ConvBNAct(fpn_dim, fpn_dim, k=3, s=1) for _ in range(self.n_down)])

        # Decoder upsample blocks to reach target_size (created lazily by max required steps)
        # We'll use enough steps to go from 64 -> 1024 if ever needed (max 4 steps to 1024),
        # but we typically target 256 (2 steps).
        self.up_blocks = nn.ModuleList([UpsampleBlock(fpn_dim) for _ in range(5)])

        # Final compress to fusion/out channels
        self.out = nn.Sequential(
            ConvBNAct(fpn_dim, fpn_dim, k=3, s=1),
            nn.Conv2d(fpn_dim, out_channels, kernel_size=1, bias=True),
        )

    def forward(self, x, target_size):
        """
        x: (B, in_channels, Ht, Wt)
        target_size: (H, W) desired output spatial size
        """
        assert target_size is not None, "target_size must be provided"
        th, tw = int(target_size[0]), int(target_size[1])

        # Build bottom-up pyramid: c3, c4, c5, c6...
        c3 = self.proj3(x)  # e.g. 64x64
        cs = [c3]
        cur = c3
        for down in self.downs:
            cur = down(cur)
            cs.append(cur)

        # Lateral projections
        lat3 = self.lat3(cs[0])
        lats = [lat3] + [lat(cs[i + 1]) for i, lat in enumerate(self.lats)]  # list length = 1 + n_down

        # Top-down FPN merges
        # Start from top level (smallest spatial)
        p = lats[-1]
        ps = [None] * len(lats)
        ps[-1] = p
        for i in range(len(lats) - 2, -1, -1):
            up = F.interpolate(p, size=lats[i].shape[-2:], mode="nearest")
            p = lats[i] + up
            ps[i] = p

        # Smooth
        ps[0] = self.smooth3(ps[0])
        for i in range(1, len(ps)):
            ps[i] = self.smooths[i - 1](ps[i])

        # Use highest-res pyramid output (p3-like)
        feat = ps[0]  # e.g. 64x64

        # Decode/upsample to target spatial size
        # We assume target is a power-of-2 multiple of feat size.
        # If not exact, we still do final interpolate.
        steps = 0
        while feat.shape[2] < th and feat.shape[3] < tw and steps < len(self.up_blocks):
            feat = self.up_blocks[steps](feat)
            steps += 1

        if feat.shape[2] != th or feat.shape[3] != tw:
            feat = F.interpolate(feat, size=(th, tw), mode="bilinear", align_corners=False)

        return self.out(feat)


class ModulatedFusion(nn.Module):
    def __init__(self, channels=64):
        super().__init__()
        self.to_gamma_beta = nn.Sequential(
            nn.Conv2d(channels, channels * 2, 3, padding=1),
            nn.BatchNorm2d(channels * 2),
            nn.ReLU(inplace=True),
            nn.Conv2d(channels * 2, channels * 2, 1),
        )
        self.post = nn.Sequential(
            nn.Conv2d(channels, channels, 3, padding=1),
            nn.BatchNorm2d(channels),
            nn.ReLU(inplace=True),
        )

    def forward(self, lidar_feat, dino_feat, return_info=False):
        gb = self.to_gamma_beta(dino_feat)
        gamma, beta = torch.chunk(gb, 2, dim=1)
        gamma = torch.tanh(gamma)
        fused = lidar_feat * (1.0 + gamma) + beta
        fused = self.post(fused)
        if return_info:
            strength = gamma.abs().mean(dim=1, keepdim=True)
            return fused, strength
        return fused


class GoalEncoder(nn.Module):
    def __init__(self, out_channels=32):
        super().__init__()
        self.encoder = nn.Sequential(
            nn.Conv2d(2, 16, 3, padding=1),
            nn.BatchNorm2d(16),
            nn.ReLU(inplace=True),
            nn.Conv2d(16, out_channels, 3, padding=1),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
        )

    def forward(self, start_map, goal_map):
        return self.encoder(torch.cat([start_map, goal_map], dim=1))


# -------------------------
# Main net (FPN-based DINO upsampling + low-res fusion)
# -------------------------

class BalancedFusionCostmapNet(nn.Module):
    """
    Key change vs your original:
      - DINO features are NOT upsampled to 1024 early.
      - We produce DINO features at fusion resolution (default 256x256).
      - Fuse + run heads at fusion resolution.
      - Upsample final logits to 1024 for loss/visualization.
    """
    def __init__(
        self,
        input_size=(1024, 1024),
        dino_feature_dim=1024,
        fusion_channels=64,
        fusion_stride=4,   # 4 -> fusion at 256 for 1024 input
        dino_fpn_dim=128,
        dino_n_down=3,
    ):
        super().__init__()
        self.input_size = tuple(input_size)
        self.fusion_stride = int(fusion_stride)
        assert self.fusion_stride in (2, 4, 8), "fusion_stride should typically be 2/4/8."

        H, W = self.input_size
        self.fusion_size = (H // self.fusion_stride, W // self.fusion_stride)

        self.lidar_encoder = LiDAREncoder(in_channels=4, out_channels=fusion_channels)

        # DINO FPN encoder outputs fusion_channels at fusion_size
        self.dino_encoder = DINOv3FPNEncoder(
            in_channels=dino_feature_dim,
            fpn_dim=dino_fpn_dim,
            out_channels=fusion_channels,
            n_down=dino_n_down,
        )

        self.fusion = ModulatedFusion(channels=fusion_channels)
        self.goal_encoder = GoalEncoder(out_channels=32)

        # Operate at fusion resolution
        self.post_fusion = nn.Sequential(
            nn.Conv2d(fusion_channels + 32, 64, 3, padding=1, bias=False),
            nn.BatchNorm2d(64),
            nn.ReLU(inplace=True),
            nn.Dropout2d(0.15),
            nn.Conv2d(64, 32, 3, padding=1, bias=False),
            nn.BatchNorm2d(32),
            nn.ReLU(inplace=True),
            nn.Dropout2d(0.15),
        )

        self.path_head = nn.Sequential(
            nn.Conv2d(32, 16, 3, padding=1, bias=False),
            nn.BatchNorm2d(16),
            nn.ReLU(inplace=True),
            nn.Dropout2d(0.15),
            nn.Conv2d(16, 1, 1, bias=True),
        )

        # Output logits; sigmoid applied after upsampling to full res
        self.costmap_head_logits = nn.Sequential(
            nn.Conv2d(32, 16, 3, padding=1, bias=False),
            nn.BatchNorm2d(16),
            nn.ReLU(inplace=True),
            nn.Dropout2d(0.15),
            nn.Conv2d(16, 1, 1, bias=True),
        )

    def _down_to_fusion(self, x,stride = None):
        # x: (B,C,H,W) -> (B,C,H/fs,W/fs)
        if x.shape[-2:] == self.fusion_size:
            return x
        if stride is not None:
            stride = int(stride)
            H,W = x.shape[-2:]
            if H % stride == 0 and W % stride == 0:
                return F.avg_pool2d(x, kernel_size=stride, stride=stride)
        # Prefer average pooling when exactly divisible (faster, stable)
        H, W = x.shape[-2:]
        if H % self.fusion_stride == 0 and W % self.fusion_stride == 0:
            return F.avg_pool2d(x, kernel_size=self.fusion_stride, stride=self.fusion_stride)
        return F.interpolate(x, size=self.fusion_size, mode="bilinear", align_corners=False)

    def _up_to_full(self, x, mode="bilinear"):
        if x.shape[-2:] == self.input_size:
            return x
        return F.interpolate(x, size=self.input_size, mode=mode, align_corners=False if mode == "bilinear" else None)

    def forward(
        self,
        lidar_data,
        dino_features,
        start_map,
        goal_map,
        return_costmap=False,
        return_fusion_weights=False
    ):
        # Full-res LiDAR encoding then downsample to fusion res
        lidar_feat_full = self.lidar_encoder(lidar_data)                  # (B,64,1024,1024)
        lidar_feat_GP = self._down_to_fusion(lidar_feat_full, stride=2)                # (B,64,512,512) if stride=2
        lidar_feat = self._down_to_fusion(lidar_feat_full)                # (B,64,256,256) if stride=4

        # DINO features come as patch grid (e.g. 64x64); build FPN and decode to fusion res
        dino_feat = self.dino_encoder(dino_features, target_size=self.fusion_size)  # (B,64,256,256)

        # Modulated fusion at fusion resolution
        if return_fusion_weights:
            fused_feat, mod_strength = self.fusion(lidar_feat, dino_feat, return_info=True)  # mod_strength at fusion res
        else:
            fused_feat = self.fusion(lidar_feat, dino_feat, return_info=False)
            mod_strength = None

        # Goal encoding (full-res) then downsample
        goal_feat_full = self.goal_encoder(start_map, goal_map)           # (B,32,1024,1024)
        goal_feat = self._down_to_fusion(goal_feat_full)                  # (B,32,256,256)

        post_feat = self.post_fusion(torch.cat([fused_feat, goal_feat], dim=1))  # (B,32,256,256)

        # Heads at fusion resolution
        path_logits_low = self.path_head(post_feat)                       # (B,1,256,256)
        path_logits = self._up_to_full(path_logits_low, mode="bilinear")  # (B,1,1024,1024)

        outputs = [path_logits]

        if return_costmap:
            costmap_logits_low = self.costmap_head_logits(post_feat)                  # (B,1,256,256)
            costmap_logits = self._up_to_full(costmap_logits_low, mode="bilinear")    # (B,1,1024,1024)
            costmap = torch.sigmoid(costmap_logits)
            outputs.append(costmap)

        if return_fusion_weights:
            # Upsample modulation strength for visualization consistency
            mod_up = self._up_to_full(mod_strength, mode="bilinear") if mod_strength is not None else None
            outputs.append(mod_up)

        outputs.append(lidar_feat_GP)  # (B,64,512,512) if stride=2; else (B,64,256,256)
        return outputs[0] if len(outputs) == 1 else tuple(outputs)


def get_dino_feature_dim(model_name):
    return DINOV3_SAT_CONFIGS.get(model_name, {"feature_dim": 1024})["feature_dim"]
