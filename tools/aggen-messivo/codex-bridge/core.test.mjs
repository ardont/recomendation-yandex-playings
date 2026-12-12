import test from 'node:test';
import assert from 'node:assert/strict';
import { Broker,config,validatedBase,assertShareable,workerCommand } from './core.mjs';
const c=()=>config({OMNIROUTE_BASE_URL:'http://127.0.0.1:20128/v1',OMNIROUTE_API_KEY:'fake-test-key',SWARM_MAX_CALLS:'1',SWARM_WORKER_SSH:'worker1',SWARM_WORKER_REPO:'/home/runner/project'});
test('refuse public plaintext and URL credentials',()=>{
 assert.throws(()=>validatedBase('http://example.org/v1'));
 assert.throws(()=>validatedBase('https://u:p@example.org/v1'));
 assert.equal(validatedBase('https://example.org/v1/'),'https://example.org/v1');
});
test('secret detection',()=>assert.throws(()=>assertShareable('token fake-test-key','fake-test-key')));
test('budget, approval, caching, response',async()=>{
 let calls=0;const b=new Broker(c(),async()=>{calls++;return new Response(JSON.stringify({choices:[{message:{content:'review'}}],usage:{prompt_tokens:10,completion_tokens:3}}))});
 const req={role:'review',task:'Review public excerpt',share_approved:true};
 await assert.rejects(b.ask({...req,share_approved:false}));
 assert.equal((await b.ask(req)).answer,'review');
 assert.equal((await b.ask(req)).cached,true);
 await assert.rejects(b.ask({...req,task:'different'}),/budget/);
 assert.equal(calls,1);assert.equal(b.status().usage.prompt_tokens,10);
});
test('429 does not retry',async()=>{let calls=0;const b=new Broker(c(),async()=>{calls++;return new Response('rate',{status:429})});await assert.rejects(b.ask({role:'scout',task:'test',share_approved:true}),/429/);assert.equal(calls,1);});
test('fixed worker jobs and pinned commit',()=>{assert.equal(workerCommand(c(),'head'),'cd /home/runner/project && git rev-parse HEAD');assert.throws(()=>workerCommand(c(),'rm'));assert.throws(()=>workerCommand(c(),'tests','bad'));assert.throws(()=>workerCommand({...c(),workerRepo:'/tmp/a;evil'},'head'));assert.match(workerCommand(c(),'tests','a'.repeat(40)),/pytest/);});
