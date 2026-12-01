"""The real game: a tiny first-person library maze.

The world model learns from this game and is tested against it. Every seed makes
a new 10 x 10 map: outer walls, one or two dividing walls with doorways, a few
pillars, and a random color and texture on every wall tile, so each place looks
different. Drawing is a raycaster: one ray per screen column, like Wolfenstein 3D.
"""

import numpy as np

SIZE = 64  # frames are SIZE x SIZE RGB
GRID = 10
PLANE = np.tan(np.radians(66 / 2))  # 66 degree field of view
MOVE = 0.15  # tiles per forward or back step
HEADINGS = 24  # 15 degrees per turn step, so 24 turns make a full circle
TURN = 2 * np.pi / HEADINGS
RADIUS = 0.2  # player radius in tiles
FOG = np.array([20, 18, 16], np.float32)

ACTIONS = ["noop", "forward", "back", "left", "right"]
NOOP, FORWARD, BACK, LEFT, RIGHT = range(5)

PALETTE = np.array([
	[110, 70, 40],  # dark wood
	[170, 120, 70],  # oak
	[150, 40, 40],  # red
	[50, 110, 60],  # green
	[40, 60, 130],  # navy
	[215, 200, 160],  # cream
	[120, 120, 120],  # stone
	[40, 130, 130],  # teal
	[200, 160, 40],  # mustard
	[100, 50, 120],  # purple
], np.float32)


class Maze:
	def __init__(self, seed):
		rng = np.random.default_rng(seed)
		self.grid, self.doors = make_map(rng)
		self.color = np.clip(PALETTE[rng.integers(len(PALETTE), size=(GRID, GRID))]
			+ rng.normal(0, 12, (GRID, GRID, 3)), 0, 255).astype(np.float32)
		self.tex = rng.integers(4, size=(GRID, GRID))
		empty = np.argwhere(self.grid == 0)
		cy, cx = empty[rng.integers(len(empty))]
		self.x, self.y, self.heading = cx + 0.5, cy + 0.5, int(rng.integers(HEADINGS))

	@property
	def theta(self):
		return self.heading * TURN

	@property
	def pose(self):
		return np.array([self.x, self.y, self.theta], np.float32)

	def set_pose(self, x, y, heading):
		self.x, self.y, self.heading = x, y, heading % HEADINGS

	def free(self, x, y):
		return all(self.grid[int(cy), int(cx)] == 0
			for cx in (x - RADIUS, x + RADIUS) for cy in (y - RADIUS, y + RADIUS))

	def step(self, action):
		if action in (FORWARD, BACK):
			s = MOVE if action == FORWARD else -MOVE
			nx, ny = self.x + s * np.cos(self.theta), self.y + s * np.sin(self.theta)
			# Walls are solid. Slide along them when the move is diagonal to the wall.
			if self.free(nx, ny):
				self.x, self.y = nx, ny
			elif self.free(nx, self.y):
				self.x = nx
			elif self.free(self.x, ny):
				self.y = ny
		elif action == LEFT:
			self.heading = (self.heading - 1) % HEADINGS
		elif action == RIGHT:
			self.heading = (self.heading + 1) % HEADINGS
		return self.render()

	def render(self):
		H = W = SIZE
		px, py = self.x, self.y
		dx, dy = np.cos(self.theta), np.sin(self.theta)
		cam = 2 * (np.arange(W) + 0.5) / W - 1
		rdx = dx - dy * PLANE * cam
		rdy = dy + dx * PLANE * cam

		# Step each ray through the grid until it hits a wall (DDA).
		mapx = np.full(W, int(px))
		mapy = np.full(W, int(py))
		ddx = np.where(rdx == 0, 1e30, np.abs(1 / np.where(rdx == 0, 1, rdx)))
		ddy = np.where(rdy == 0, 1e30, np.abs(1 / np.where(rdy == 0, 1, rdy)))
		stepx = np.where(rdx < 0, -1, 1)
		stepy = np.where(rdy < 0, -1, 1)
		sdx = np.where(rdx < 0, px - mapx, mapx + 1 - px) * ddx
		sdy = np.where(rdy < 0, py - mapy, mapy + 1 - py) * ddy
		hit = np.zeros(W, bool)
		side = np.zeros(W, int)
		for _ in range(3 * GRID):
			gx = ~hit & (sdx < sdy)
			gy = ~hit & ~(sdx < sdy)
			sdx[gx] += ddx[gx]
			mapx[gx] += stepx[gx]
			side[gx] = 0
			sdy[gy] += ddy[gy]
			mapy[gy] += stepy[gy]
			side[gy] = 1
			hit |= self.grid[mapy, mapx] > 0
			if hit.all():
				break
		dist = np.maximum(np.where(side == 0, sdx - ddx, sdy - ddy), 1e-3)
		self.depth = dist

		# Walls: color and texture of the tile hit, darker on one side, fading into fog.
		u = np.where(side == 0, py + dist * rdy, px + dist * rdx)
		u -= np.floor(u)
		height = H / dist
		rows = np.arange(H)[:, None] + 0.5
		v = (rows - (H / 2 - height / 2)) / height
		wall = (v >= 0) & (v < 1)
		shade = texture(self.tex[mapy, mapx], u, v) * np.where(side == 1, 0.75, 1.0)
		fog = np.exp(-dist * 0.18)[:, None]
		wall_rgb = self.color[mapy, mapx] * fog + FOG * (1 - fog)  # (W, 3)
		img = wall_rgb[None] * shade[..., None]

		# Floor: a dim checkerboard tied to the world, so movement is visible.
		# Ceiling: plain, darker with distance.
		p = np.abs(rows - H / 2)
		row_dist = (H / 2) / np.maximum(p, 0.5)  # (H, 1)
		fx = px + row_dist * rdx
		fy = py + row_dist * rdy
		checker = ((np.floor(fx) + np.floor(fy)) % 2 == 0)
		ffog = np.exp(-row_dist * 0.18)[..., None]
		floor = np.where(checker[..., None], [95, 75, 55], [75, 58, 42]) * ffog + FOG * (1 - ffog)
		ceil = np.broadcast_to(np.array([45, 40, 50]) * ffog + FOG * (1 - ffog), (H, W, 3))
		bg = np.where((rows > H / 2)[..., None], floor, ceil)
		img = np.where(wall[..., None], img, bg)
		return np.clip(img, 0, 255).astype(np.uint8)


def texture(tex, u, v):
	"""Brightness multiplier for each pixel. tex and u are per column, v is per pixel."""
	book = np.sin(np.floor(u * 10 + 1) * 12.9898) * 43758.5453
	book = 0.7 + 0.45 * (book - np.floor(book))
	shelf = np.where((v * 4) % 1 < 0.12, 0.45, book)  # bookshelf
	edge = (u < 0.1) | (u > 0.9) | (v < 0.1) | (v > 0.9)
	panel = np.where(edge, 0.65, 1.0)  # framed panel
	bands = np.where((v * 6) % 1 < 0.5, 0.8, 1.05)  # horizontal bands
	return np.select([tex == 1, tex == 2, tex == 3], [shelf, panel, bands], 1.0)


def make_map(rng):
	g = np.zeros((GRID, GRID), np.int8)
	g[0, :] = g[-1, :] = g[:, 0] = g[:, -1] = 1
	c = int(rng.integers(3, 7))
	g[1:-1, c] = 1
	r = int(rng.integers(3, 7))
	horizontal = rng.random() < 0.7
	if horizontal:
		g[r, 1:-1] = 1
	doors = []
	rows = [i for i in range(1, GRID - 1) if not (horizontal and i == r)]
	for i in rng.choice(rows, size=1 + int(rng.random() < 0.5), replace=False):
		g[i, c] = 0
		doors.append((c, int(i)))
	if horizontal:
		for lo, hi in ((1, c), (c + 1, GRID - 1)):
			dc = int(rng.integers(lo, hi))
			g[r, dc] = 0
			doors.append((dc, r))
	near_door = {(x + ox, y + oy) for x, y in doors for ox, oy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))}
	empty = [(x, y) for y, x in np.argwhere(g == 0) if (x, y) not in near_door]
	for k in rng.choice(len(empty), size=int(rng.integers(0, 4)), replace=False):
		x, y = empty[k]
		g[y, x] = 1
	return g, doors
