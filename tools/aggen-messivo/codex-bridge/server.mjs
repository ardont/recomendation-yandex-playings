import { Server } from '@modelcontextprotocol/sdk/server/index.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { CallToolRequestSchema,ListToolsRequestSchema } from '@modelcontextprotocol/sdk/types.js';
import { Broker,config,workerRun } from './core.mjs';
const c=config(), broker=new Broker(c);
const server=new Server({name:'aggen-codex-bridge',version:'0.1.0'},{capabilities:{tools:{}}});
const tools=[
  {name:'swarm_status',description:'Read local budgets, configured roles, usage and worker availability; no network call.',inputSchema:{type:'object',properties:{},additionalProperties:false}},
  {name:'delegate_analysis',description:'Ask a configured external model for bounded advisory analysis of selected non-sensitive text. Requires explicit permission to share. Does not read files, execute commands, or modify code.',inputSchema:{type:'object',properties:{role:{type:'string',enum:['scout','review','design']},task:{type:'string',maxLength:4000},evidence:{type:'string',maxLength:26000},share_approved:{type:'boolean'}},required:['role','task','share_approved'],additionalProperties:false}},
  {name:'worker_job',description:'Opt-in fixed job on a preconfigured trusted SSH checkout. No arbitrary commands. For tests/smoke the full expected commit SHA is mandatory. Confirm job with user first.',inputSchema:{type:'object',properties:{job:{type:'string',enum:['head','status','tests','smoke']},expected_sha:{type:'string'},approved:{type:'boolean'}},required:['job','approved'],additionalProperties:false}},
];
server.setRequestHandler(ListToolsRequestSchema,async()=>({tools}));
let workerBusy=false;
server.setRequestHandler(CallToolRequestSchema,async({params:{name,arguments:args={}}})=>{
  try{
    let result;
    if(name==='swarm_status')result=broker.status();
    else if(name==='delegate_analysis')result=await broker.ask(args);
    else if(name==='worker_job'){
      if(workerBusy)throw Error('Worker slot occupied');
      workerBusy=true;try{result=await workerRun(c,args);}finally{workerBusy=false;}
    }else throw Error('Unknown tool');
    return {content:[{type:'text',text:JSON.stringify(result)}],isError:result.status!==undefined&&result.status!=='completed'};
  }catch(e){return {content:[{type:'text',text:String(e.message||'Operation failed').slice(0,500)}],isError:true};}
});
await server.connect(new StdioServerTransport());
