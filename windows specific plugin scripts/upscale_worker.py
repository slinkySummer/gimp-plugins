#!/usr/bin/env python3
import sys
import torch
from PIL import Image as PILImage

MODEL_CONFIGS = {
    "Kim2091/UltraSharp": {"type": "spandrel", "tile_size": 768, "tile_overlap": 4},
    "Phips/4xBHI_dat2_real": {"type": "spandrel", "tile_size": 512, "tile_overlap": 4},
    "Phips/4xRealWebPhoto_v4_dat2": {"type": "spandrel", "tile_size": 512, "tile_overlap": 4},
    "OzzyGT/DAT_X4": {"type": "spandrel", "tile_size": 512, "tile_overlap": 4},
    "OzzyGT/4xRemacri": {"type": "spandrel", "tile_size": 768, "tile_overlap": 4},
    "CompVis/ldm-super-resolution-4x-openimages": {"type": "ldm", "num_inference_steps": 50, "eta": 1},
    "stabilityai/stable-diffusion-x4-upscaler": {
        "type": "sd_upscale",
        "prompt": "high quality, detailed, sharp image, 8k",
        "num_inference_steps": 20,
        "noise_level": 10,
    },
}

def main():
    model_id, input_path, output_path = sys.argv[1], sys.argv[2], sys.argv[3]
    cfg = MODEL_CONFIGS[model_id]
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model_type = cfg["type"]

    pil_image = PILImage.open(input_path).convert("RGB")

    if model_type == "spandrel":
        from image_gen_aux import UpscaleWithModel
        upscaler = UpscaleWithModel.from_pretrained(model_id).to(device)
        result = upscaler(
            pil_image,
            tiling=True,
            tile_width=cfg["tile_size"],
            tile_height=cfg["tile_size"],
            overlap=cfg["tile_overlap"],
        )
    elif model_type == "ldm":
        from diffusers import LDMSuperResolutionPipeline
        upscaler = LDMSuperResolutionPipeline.from_pretrained(model_id).to(device)
        if device == "cuda":
            upscaler = upscaler.to(torch.float16)
        result = upscaler(
            pil_image,
            num_inference_steps=cfg["num_inference_steps"],
            eta=cfg["eta"],
        ).images[0]
    else:
        from diffusers import StableDiffusionUpscalePipeline
        dtype = torch.float16 if device == "cuda" else torch.float32
        upscaler = StableDiffusionUpscalePipeline.from_pretrained(
            model_id, variant="fp16", torch_dtype=dtype
        )
        upscaler.enable_attention_slicing()
        upscaler.enable_vae_slicing()
        upscaler.enable_vae_tiling()
        if device == "cuda":
            upscaler.enable_model_cpu_offload()
        else:
            upscaler.to(device)
        result = upscaler(
            prompt=cfg["prompt"],
            image=pil_image,
            num_inference_steps=cfg["num_inference_steps"],
            noise_level=cfg["noise_level"],
        ).images[0]

    result.save(output_path, "PNG")

if __name__ == "__main__":
    main()
