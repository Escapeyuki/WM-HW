"""The world model: given the last few frames and a key press, predict the next frame.

No map, no raycaster, no rules inside. Everything it knows about walls, turning and
walking it learned from recorded play. The optional memory is a store of frames the
model itself generated, looked up by where the player thinks it is.
"""

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from collect import MEM_SKIP
from env import BACK, FORWARD, HEADINGS, LEFT, MOVE, RIGHT, TURN

N_ACTIONS = 5


def relative_pose(target, mem):
	"""Where the memory frame was taken, seen from the target pose: forward, sideways, sin and cos of the turn."""
	dx, dy = mem[..., 0] - target[..., 0], mem[..., 1] - target[..., 1]
	c, s = torch.cos(target[..., 2]), torch.sin(target[..., 2])
	fwd = (dx * c + dy * s).clamp(-4, 4) / 2
	side = (-dx * s + dy * c).clamp(-4, 4) / 2
	dth = mem[..., 2] - target[..., 2]
	return torch.stack([fwd, side, torch.sin(dth), torch.cos(dth)], -1)


class Block(nn.Module):
	def __init__(self, cin, cout, cdim):
		super().__init__()
		self.conv1 = nn.Conv2d(cin, cout, 3, padding=1)
		self.norm1 = nn.GroupNorm(8, cout)
		self.conv2 = nn.Conv2d(cout, cout, 3, padding=1)
		self.norm2 = nn.GroupNorm(8, cout)
		self.cond = nn.Linear(cdim, cout)
		self.skip = nn.Conv2d(cin, cout, 1) if cin != cout else nn.Identity()

	def forward(self, x, c):
		h = F.silu(self.norm1(self.conv1(x)))
		h = h + self.cond(c)[:, :, None, None]  # the key press reaches every layer
		h = F.silu(self.norm2(self.conv2(h)))
		return h + self.skip(x)


class WorldModel(nn.Module):
	"""A small U-Net: 64 -> 32 -> 16 -> 8 pixels and back up, with skip connections."""

	def __init__(self, context=4, memory=False, width=32):
		super().__init__()
		self.config = dict(context=context, memory=memory, width=width)
		self.context, self.memory = context, memory
		cdim = 128
		self.embed = nn.Sequential(nn.Linear(N_ACTIONS + 4, cdim), nn.SiLU(), nn.Linear(cdim, cdim))
		w0, w1, w2 = width, width * 2, width * 4
		self.inp = nn.Conv2d(3 * context + (3 if memory else 0), w0, 3, padding=1)
		self.e0 = Block(w0, w0, cdim)
		self.down0 = nn.Conv2d(w0, w0, 4, 2, 1)
		self.e1 = Block(w0, w1, cdim)
		self.down1 = nn.Conv2d(w1, w1, 4, 2, 1)
		self.e2 = Block(w1, w2, cdim)
		self.down2 = nn.Conv2d(w2, w2, 4, 2, 1)
		self.mid1 = Block(w2, w2, cdim)
		self.mid2 = Block(w2, w2, cdim)
		self.d2 = Block(w2 + w2, w2, cdim)
		self.d1 = Block(w2 + w1, w1, cdim)
		self.d0 = Block(w1 + w0, w0, cdim)
		self.out = nn.Conv2d(w0, 3, 3, padding=1)

	def forward(self, context, action, mem=None, rel=None):
		"""context (B, K, 3, H, W) in 0..1, action (B,), mem (B, 3, H, W), rel (B, 4). Returns (B, 3, H, W)."""
		x = context.flatten(1, 2)
		if self.memory:
			x = torch.cat([x, mem], 1)
		else:
			rel = torch.zeros(len(x), 4, device=x.device)
		c = self.embed(torch.cat([F.one_hot(action.long(), N_ACTIONS).float(), rel], 1))
		up = lambda t: F.interpolate(t, scale_factor=2, mode="nearest")
		h0 = self.e0(self.inp(x * 2 - 1), c)
		h1 = self.e1(self.down0(h0), c)
		h2 = self.e2(self.down1(h1), c)
		h = self.mid2(self.mid1(self.down2(h2), c), c)
		h = self.d2(torch.cat([up(h), h2], 1), c)
		h = self.d1(torch.cat([up(h), h1], 1), c)
		h = self.d0(torch.cat([up(h), h0], 1), c)
		return torch.sigmoid(self.out(h))


def load(path, device):
	ckpt = torch.load(path, map_location="cpu")
	model = WorldModel(**ckpt["config"])
	model.load_state_dict({k: v.float() for k, v in ckpt["state"].items()})
	return model.to(device).eval(), ckpt


class Dreamer:
	"""Runs a world model on its own output, one key press at a time.

	It never sees the real game after the first frame. Its pose is dead reckoning:
	where the keys say the player should be, ignoring walls.
	"""

	def __init__(self, model, device):
		self.model, self.device = model, device

	def reset(self, frame):
		f = torch.from_numpy(frame).to(self.device).permute(2, 0, 1).float() / 255
		self.ctx = [f] * self.model.context
		self.bank_frames = [f]
		self.bank_poses = [torch.zeros(3, device=self.device)]
		self.x = self.y = 0.0
		self.h = 0

	def _move(self, action):
		if action in (FORWARD, BACK):
			s = MOVE if action == FORWARD else -MOVE
			self.x += s * np.cos(self.h * TURN)
			self.y += s * np.sin(self.h * TURN)
		elif action == LEFT:
			self.h -= 1
		elif action == RIGHT:
			self.h += 1
		return torch.tensor([self.x, self.y, (self.h % HEADINGS) * TURN], device=self.device, dtype=torch.float32)

	def observe(self, action, frame):
		"""Show the model a real frame instead of letting it draw one (like showing it the room first)."""
		target = self._move(action)
		f = torch.from_numpy(frame).to(self.device).permute(2, 0, 1).float() / 255
		self.ctx = self.ctx[1:] + [f]
		self.bank_frames.append(f)
		self.bank_poses.append(target)

	@torch.no_grad()
	def step(self, action):
		target = self._move(action)
		mem = rel = None
		if self.model.memory:
			n = max(1, len(self.bank_poses) - MEM_SKIP)
			poses = torch.stack(self.bank_poses[:n])
			dang = torch.abs((poses[:, 2] - target[2] + np.pi) % (2 * np.pi) - np.pi)
			j = int((torch.hypot(poses[:, 0] - target[0], poses[:, 1] - target[1]) + dang).argmin())
			mem = self.bank_frames[j][None]
			rel = relative_pose(target[None], poses[j][None])
		ctx = torch.stack(self.ctx[-self.model.context:])[None]
		act = torch.tensor([action], device=self.device)
		out = self.model(ctx, act, mem, rel)[0]
		self.ctx = self.ctx[1:] + [out]
		self.bank_frames.append(out)
		self.bank_poses.append(target)
		return (out.permute(1, 2, 0).clamp(0, 1) * 255).round().byte().cpu().numpy()
