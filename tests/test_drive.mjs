import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { parsePath, driveLoop, makeLoop } from "../web/js/drive.js";
const { nodes, waypoints } = JSON.parse(await readFile(new URL("../deploy/hangzhou-loop.json", import.meta.url), "utf8"));

// 配置中的服务端点仅表示时间。测试在经纬度上构造弯道，完全不依赖第三方线路。
const fixture = nodes.map(([x,y]) => [x+0.005, y-0.001]);
const plan = stops => stops.flatMap(([x,y],i) => i ?
  [[(x+stops[i-1][0])/2+0.001,(y+stops[i-1][1])/2], [x,y]] : [[x,y]]);
const paths = [plan(fixture.slice(0,5)),plan([...fixture.slice(4),fixture[0]])];

test("36 车、围栏、历史路线共用两次在线查询，闭环经过各自的站点",async()=>{
  const seen=[];
  const loop=await driveLoop({loop:{nodes, waypoints:fixture}},async (_,p)=>{seen.push(p);return plan(p);});
  for(let i=0;i<36;i++){
    const k=i%8, xy=loop.locate(nodes[k]).xy;
    assert.deepEqual(xy,fixture[k]);
    assert.deepEqual(loop.locate(nodes[k].map(n=>+n.toFixed(5))).xy.map((v)=>+v.toFixed(4)),fixture[k].map(v=>+v.toFixed(4)));
  }
  assert.deepEqual(seen,[fixture.slice(0,5),[...fixture.slice(4),fixture[0]]]);
  assert.equal(waypoints.length,8);
});
test("抽稀直线恢复途经弯道，越过第八站后到第一站，停靠时不多跑一圈",()=>{
  const loop=makeLoop(nodes,fixture,paths);
  const path=loop.trace([nodes[7],nodes[0],nodes[1]]);
  for(const p of [paths[1].at(-2),fixture[0],paths[0][1]])assert.ok(path.some(q=>q[0]===p[0]&&q[1]===p[1]));
  assert.ok(path.length < 9);
  assert.equal(loop.trace([nodes[0],nodes[0],nodes[0]]).length,3);
  assert.throws(()=>loop.locate([120.1,30.1]));
});
test("错误、出界或跳过途经点的结果不会用于回放",async()=>{
  assert.equal(parsePath(fixture.join(';')+';').length,8);
  for(const bad of ['','not a line','120,31',fixture.join(';')+';NaN,30.1'])assert.throws(()=>parsePath(bad));
  assert.throws(()=>makeLoop(nodes,fixture, [paths[0].slice(1),paths[1]]));
  await assert.rejects(driveLoop({loop:{nodes,waypoints}},async()=>{throw new Error("offline")}));
});

test("道路进度在首尾连续，实时尾迹和回放都保留拐点", () => {
  const loop = makeLoop(nodes, fixture, paths);
  const origin = loop.locate(nodes[0]), next = loop.locate(nodes[1]);
  const prior = loop.sample(-8), after = loop.sample(7);
  assert.ok(Math.abs(loop.delta(prior.progress, after.progress) - 15) < 0.01);
  assert.deepEqual(loop.segment(prior, after)[1], origin.xy);
  assert.deepEqual(loop.segment(origin, next), loop.trace([nodes[0], nodes[1]]));
  assert.deepEqual(loop.segment(next, origin), loop.segment(origin, next).reverse());
  assert.ok(loop.segment(origin, next).some(p => p === paths[0][1]));
});

test("删除站点往返道路的直线支线，按实际弯道上的围栏边界校准进度", () => {
  const p = fixture[0], off = [p[0] + .0008, p[1]];
  const stops = [off, ...fixture.slice(1)], center = nodes[0];
  const bend = [p[0], p[1] + .001];
  const loop = makeLoop(nodes, stops, [[off,p,bend,...paths[0].slice(1)], [...paths[1],off]],
    [{shape:"circle",points:[center],radius:220}]);
  assert.deepEqual(loop.locate(center).xy,p);
  const dist = (u, v) => Math.hypot((v[0]-u[0])*111320*Math.cos(u[1]*Math.PI/180),(v[1]-u[1])*111320);
  for (const i of [1,7]) {
    const raw = center.map((v,k)=>v+(nodes[i][k]-v)*220/dist(center,nodes[i]));
    assert.ok(Math.abs(dist(p, loop.locate(raw).xy)-220)<0.5);
  }
  assert.ok(!loop.trace([nodes[7],center,nodes[1]]).includes(off));
});
