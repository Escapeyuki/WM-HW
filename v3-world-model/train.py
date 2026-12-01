"""Train one world model on the recorded play.

  python train.py --name short --context 4
  python train.py --name long --context 16
  python train.py --name memory --context 4 --memory

Self forcing (fine-tune a trained model on frames it drew itself):

  python train.py --name memory-sf --init checkpoints/memory.pt --self-forcing 8 --steps 2000 --lr 1e-4
"""

import argparse
import json
import math
import os
import time

import numpy as np
import torch
import torch.nn.functional as F

from model import WorldModel, relative_pose


def load_split(split, device):
	frames = torch.from_numpy(np.load(f"data/{split}_frames.npy")).to(device).permute(0, 1, 4, 2, 3).contiguous()
	meta = np.load(f"data/{split}_meta.npz")
	return dict(
		frames=frames,
		actions=torch.from_numpy(meta["actions"].astype(np.int64)).to(device),
		drposes=torch.from_numpy(meta["drposes"]).to(device),
		mem=torch.from_numpy(meta["mem"].astype(np.int64)).to(device),
	)


def real_context(data, e, t, K):
	idx = (t[:, None] + torch.arange(-K + 1, 1, device=t.device)).clamp(min=0)
	return data["frames"][e[:, None], idx].float() / 255


@torch.no_grad()
def own_context(model, data, e, t, K, memory, r):
	"""The context for predicting frame t + 1, with its last r frames drawn by the model itself
	from the real frames before them. This is what the model sees when it plays on its own."""
	F_ = data["frames"]
	ctx = list(real_context(data, e, t - r, K).unbind(1))
	for i in range(r):
		s = t - r + i
		mem = rel = None
		if memory:
			j = data["mem"][e, s]
			mem = F_[e, j].float() / 255
			rel = relative_pose(data["drposes"][e, s + 1], data["drposes"][e, j])
		ctx.append(model(torch.stack(ctx[-K:], 1), data["actions"][e, s], mem, rel))
	return torch.stack(ctx[-K:], 1)


def batch(data, e, t, K, memory, noise, ctx=None):
	"""Inputs and target for predicting frame t + 1 of episode e."""
	F_ = data["frames"]
	if ctx is None:
		ctx = real_context(data, e, t, K)
	target = F_[e, t + 1].float() / 255
	mem = rel = None
	if memory:
		j = data["mem"][e, t]
		mem = F_[e, j].float() / 255
		rel = relative_pose(data["drposes"][e, t + 1], data["drposes"][e, j])
	if noise:
		# GameNGen's trick: noisy inputs teach the model to cope with its own imperfect frames.
		sigma = torch.rand(len(e), 1, 1, 1, device=e.device) * 0.1
		ctx = ctx + torch.randn_like(ctx) * sigma[:, None]
		if memory:
			mem = mem + torch.randn_like(mem) * sigma
	return ctx, data["actions"][e, t], mem, rel, target


def psnr(mse):
	return 10 * math.log10(1 / max(mse, 1e-10))


@torch.no_grad()
def validate(model, val, n=2000, seed=0):
	g = torch.Generator(device="cpu").manual_seed(seed)
	E, T = val["actions"].shape
	e = torch.randint(E, (n,), generator=g).to(val["frames"].device)
	t = torch.randint(T, (n,), generator=g).to(val["frames"].device)
	model_mse = copy_mse = 0.0
	for i in range(0, n, 250):
		ctx, a, mem, rel, target = batch(val, e[i:i + 250], t[i:i + 250], model.context, model.memory, noise=False)
		model_mse += F.mse_loss(model(ctx, a, mem, rel), target, reduction="sum").item()
		copy_mse += F.mse_loss(ctx[:, -1], target, reduction="sum").item()
	size = n * target[0].numel()
	return dict(model_psnr=psnr(model_mse / size), copy_last_frame_psnr=psnr(copy_mse / size))


@torch.no_grad()
def validate_own(model, val, r=8, n=500, seed=0):
	"""PSNR of the frame drawn after r frames the model drew itself."""
	g = torch.Generator(device="cpu").manual_seed(seed)
	E, T = val["actions"].shape
	e = torch.randint(E, (n,), generator=g).to(val["frames"].device)
	t = torch.randint(r, T, (n,), generator=g).to(val["frames"].device)
	mse = 0.0
	for i in range(0, n, 250):
		ei, ti = e[i:i + 250], t[i:i + 250]
		ctx = own_context(model, val, ei, ti, model.context, model.memory, r)
		ctx, a, mem, rel, target = batch(val, ei, ti, model.context, model.memory, noise=False, ctx=ctx)
		mse += F.mse_loss(model(ctx, a, mem, rel), target, reduction="sum").item()
	return psnr(mse / (n * target[0].numel()))


if __name__ == "__main__":
	ap = argparse.ArgumentParser()
	ap.add_argument("--name", required=True)
	ap.add_argument("--context", type=int, default=4)
	ap.add_argument("--memory", action="store_true")
	ap.add_argument("--steps", type=int, default=8000)
	ap.add_argument("--batch", type=int, default=64)
	ap.add_argument("--lr", type=float, default=3e-4)
	ap.add_argument("--init", help="checkpoint to start from (its context and memory settings are used)")
	ap.add_argument("--self-forcing", type=int, default=0, metavar="R",
		help="before each training step, let the model draw up to R frames itself and train on those")
	args = ap.parse_args()

	device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
	torch.manual_seed(0)
	train, val = load_split("train", device), load_split("val", device)
	E, T = train["actions"].shape
	if args.init:
		ckpt = torch.load(args.init, map_location="cpu")
		model = WorldModel(**ckpt["config"])
		model.load_state_dict({k: v.float() for k, v in ckpt["state"].items()})
		model = model.to(device)
		args.context, args.memory = model.context, model.memory
	else:
		model = WorldModel(context=args.context, memory=args.memory).to(device)
	n_params = sum(p.numel() for p in model.parameters())
	print(f"{args.name}: {n_params / 1e6:.2f}M parameters, {E * T:,} training transitions, device {device}")
	opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
	warmup = 100 if args.init else 500
	sched = torch.optim.lr_scheduler.LambdaLR(
		opt, lambda s: min(1, (s + 1) / warmup) * 0.5 * (1 + math.cos(math.pi * min(s, args.steps) / args.steps)))

	log, start, running = [], time.time(), 0.0
	for step in range(1, args.steps + 1):
		e = torch.randint(E, (args.batch,), device=device)
		r = int(torch.randint(args.self_forcing + 1, (1,))) if args.self_forcing else 0
		t = torch.randint(r, T, (args.batch,), device=device)
		ctx = own_context(model, train, e, t, args.context, args.memory, r) if r else None
		ctx, a, mem, rel, target = batch(train, e, t, args.context, args.memory, noise=True, ctx=ctx)
		loss = F.l1_loss(model(ctx, a, mem, rel), target)
		opt.zero_grad(set_to_none=True)
		loss.backward()
		opt.step()
		sched.step()
		running += loss.item() if step % 50 == 0 else 0
		if step % 500 == 0:
			model.eval()
			v = validate(model, val, n=500)
			model.train()
			mins = (time.time() - start) / 60
			log.append(dict(step=step, minutes=round(mins, 2), train_l1=round(running / 10, 5), **{k: round(x, 2) for k, x in v.items()}))
			running = 0.0
			print(json.dumps(log[-1]), flush=True)

	model.eval()
	final = validate(model, val)
	final["after_8_own_frames_psnr"] = validate_own(model, val)
	print("final", json.dumps(final))
	os.makedirs("checkpoints", exist_ok=True)
	torch.save(dict(config=model.config, state={k: v.half() for k, v in model.state_dict().items()},
		log=log, val=final, params=n_params, minutes=(time.time() - start) / 60,
		init=args.init, self_forcing=args.self_forcing, steps=args.steps), f"checkpoints/{args.name}.pt")
	print(f"saved checkpoints/{args.name}.pt after {(time.time() - start) / 60:.1f} min")
