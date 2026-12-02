"""Input raster + satellite image -> traversability costmap (OGNav model)."""
import os

import numpy as np
import torch
import cv2
from PIL import Image
from ognav.costmap.model import (
    BalancedFusionCostmapNet,
    DINOv3SATFeatureExtractor,
    get_dino_feature_dim,
    DEFAULT_DINO_MODEL,
)

DEFAULT_WEIGHTS = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                               'weights', 'ognav_costmap.pth')


def _percentile01(x: np.ndarray, p_lo=2.0, p_hi=98.0) -> np.ndarray:
    x = x.astype(np.float32)
    lo = float(np.percentile(x, p_lo))
    hi = float(np.percentile(x, p_hi))
    return np.clip((x - lo) / (hi - lo + 1e-6), 0.0, 1.0).astype(np.float32)


def _zscore(x: np.ndarray) -> np.ndarray:
    x = x.astype(np.float32)
    m = float(np.mean(x))
    s = float(np.std(x))
    if s > 1e-6:
        return ((x - m) / s).astype(np.float32)
    return (x * 0.0).astype(np.float32)


def load_lidar_tensor(
    lidar: np.ndarray,
    target_size=(1024, 1024),
    slope_max_rad=0.7,
    intensity_norm="percentile",  # {"percentile","zscore","none"}
    height_norm="none",           # {"none","zscore","percentile"}
) -> torch.Tensor:
    """HxWx>=4 [height, slope(rad), intensity, OSM] -> (4,Ht,Wt) float tensor,
    with the preprocessing the model was trained with."""
    if lidar.ndim != 3 or lidar.shape[2] < 4:
        raise ValueError(f"Expected LiDAR HxWx>=4, got {lidar.shape}")

    lidar = lidar[:, :, :4].astype(np.float32).copy()

    Ht, Wt = tuple(target_size)
    if lidar.shape[:2] != (Ht, Wt):
        out = np.zeros((Ht, Wt, 4), dtype=np.float32)
        for c in (0, 1, 2):
            out[:, :, c] = cv2.resize(lidar[:, :, c], (Wt, Ht),
                                      interpolation=cv2.INTER_LINEAR)
        osm_rs = cv2.resize(lidar[:, :, 3], (Wt, Ht),
                            interpolation=cv2.INTER_NEAREST)
        out[:, :, 3] = np.where(osm_rs > 1.0, 2.0, 1.0).astype(np.float32)
        lidar = out

    slope = np.clip(lidar[:, :, 1], 0.0, float(slope_max_rad))
    lidar[:, :, 1] = (slope / (float(slope_max_rad) + 1e-6)).astype(np.float32)

    intensity_norm = str(intensity_norm).lower()
    height_norm = str(height_norm).lower()

    if intensity_norm == "percentile":
        lidar[:, :, 2] = _percentile01(lidar[:, :, 2])
    elif intensity_norm == "zscore":
        lidar[:, :, 2] = _zscore(lidar[:, :, 2])
    elif intensity_norm != "none":
        raise ValueError(f"Unknown intensity_norm={intensity_norm}")

    if height_norm == "percentile":
        lidar[:, :, 0] = _percentile01(lidar[:, :, 0])
    elif height_norm == "zscore":
        lidar[:, :, 0] = _zscore(lidar[:, :, 0])
    elif height_norm != "none":
        raise ValueError(f"Unknown height_norm={height_norm}")

    return torch.from_numpy(lidar).permute(2, 0, 1).contiguous().float()

def post_processing(costmap: np.ndarray, osm: np.ndarray) -> np.ndarray:
    """Return a *new* costmap with OSM class overrides applied."""
    out = costmap.copy()
    osm_i = np.rint(osm).astype(np.int32)      # guard against float drift
    out[osm_i == 1] = 0.05                     # OSM track -> cheap
    out[(osm_i == 4) | (osm_i == 5)] = 0.95    # -> expensive
    return out


def load_dino_features(
    *,
    tiff,
    target_size=(1024, 1024),
    dino_extractor: "DINOv3SATFeatureExtractor",
) -> torch.Tensor:
    """Satellite image -> DINO feature tensor (C, Hpatch, Wpatch)."""
    img = np.asarray(tiff).astype(np.float32)
    lo = np.percentile(img, 2)
    hi = np.percentile(img, 98)
    img01 = np.clip((img - lo) / (hi - lo + 1e-6), 0, 1)
    Ht, Wt = tuple(target_size)
    if img01.shape[:2] != (Ht, Wt):
        img01 = cv2.resize(img01, (Wt, Ht), interpolation=cv2.INTER_LINEAR)
    img_uint8 = (img01 * 255).astype(np.uint8)
    pil = Image.fromarray(img_uint8)

    feats_bchw = dino_extractor.extract_features([pil])
    return feats_bchw.squeeze(0).detach().cpu()


def load_checkpoint_state_dict(ckpt_path: str) -> dict:
    ckpt = torch.load(ckpt_path, map_location="cpu")
    if isinstance(ckpt, dict) and "model_state_dict" in ckpt:
        return ckpt["model_state_dict"]
    if isinstance(ckpt, dict):
        return ckpt
    raise ValueError(f"Unsupported checkpoint format at {ckpt_path}")


# ---------------------------------------------------------------------- #
# Model and DINO extractor: built once per device, reused per call.
# ---------------------------------------------------------------------- #
_CACHE = {}


def _get_model_and_extractor(device, weights):
    key = (str(device), os.path.abspath(weights))
    if key not in _CACHE:
        _CACHE.clear()
        extractor = DINOv3SATFeatureExtractor(model_name=DEFAULT_DINO_MODEL, freeze=True,
                                              device=str(device), patch_size=16)
        model = BalancedFusionCostmapNet(
            input_size=(1024, 1024),
            dino_feature_dim=get_dino_feature_dim(DEFAULT_DINO_MODEL),
            fusion_channels=64,
        ).to(device)
        model.load_state_dict(load_checkpoint_state_dict(weights), strict=True)
        model.eval().float()
        _CACHE[key] = (extractor, model)
    return _CACHE[key]


def release_model():
    """Free the cached model (and its GPU memory)."""
    _CACHE.clear()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def costmap_gen(input_map, image, device="cpu", weights=DEFAULT_WEIGHTS):
    """(H,W,4) input raster + satellite image (PIL, same frame) ->
    (costmap, terrain_costmap), both (H,W) float32 in [0,1], 1 = high cost.

    terrain_costmap is the model output; costmap adds the OSM overrides
    (tracks cheap, buildings/water expensive).
    """
    device = torch.device(device)
    extractor, model = _get_model_and_extractor(device, weights)

    data = np.asarray(input_map, dtype=np.float32).copy()
    shape = data.shape[:2]
    osm = data[:, :, 3].copy()
    data[:, :, 3] = 2            # the model sees a neutral OSM channel (as trained)

    start_map = torch.zeros((1, 1, 1024, 1024), dtype=torch.float32, device=device)
    goal_map = torch.zeros_like(start_map)
    lidar_tensor = load_lidar_tensor(data).unsqueeze(0).to(device)
    dino_tensor = load_dino_features(
        tiff=image, dino_extractor=extractor).unsqueeze(0).to(device).float()

    with torch.no_grad():
        _, costmap, _ = model(lidar_tensor, dino_tensor, start_map, goal_map,
                              return_costmap=True, return_fusion_weights=False)
        costmap = 1 - costmap
        if shape != (1024, 1024):
            costmap = torch.nn.functional.interpolate(
                costmap, size=shape, mode="bilinear", align_corners=False)
        terrain = costmap.squeeze().cpu().numpy().astype(np.float32)

    return post_processing(terrain, osm).astype(np.float32), terrain
