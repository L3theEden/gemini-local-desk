// Exercise the browser stream lifecycle without a live service or real timers.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname,"../localdesk/static/stream.js"),"utf8");
const encoder = new TextEncoder();
const flush = async () => {for (let i = 0; i < 8; i++) await Promise.resolve();};
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes,no) => {resolve = yes; reject = no;});
  return {promise,resolve,reject};
}
function harness() {
  const listeners = {}, timers = new Map(), calls = [], statuses = [];
  let timerId = 0, eventCount = 0, token = "first-token";
  const context = vm.createContext({AbortController,TextDecoder,
    window:{addEventListener(name,callback) {listeners[name] = callback;}},
    setTimeout(callback,delay) {const id = ++timerId; timers.set(id,{callback,delay}); return id;},
    clearTimeout(id) {timers.delete(id);},
    fetch(url,options) {
      const response = deferred(), reads = [];
      calls.push({url,options,reads,
        respond(status = 200) {response.resolve({status,ok:status === 200,
          body:{getReader() {return {read() {const next = deferred(); reads.push(next); return next.promise;}};}}});},
        reject:response.reject});
      return response.promise;
    }
  });
  vm.runInContext(source + "\nthis.makeStream = createEventStream;",context);
  const stream = context.makeStream({getToken:() => token,
    onEvent:() => {eventCount++;},onStatusChange:state => statuses.push(state)});
  return {stream,calls,statuses,timers,
    setToken(next) {token = next;},
    event(name,persisted = false) {listeners[name]({persisted});},
    eventCount:() => eventCount,
    run(delay) {
      for (const [id,timer] of [...timers]) if (timer.delay === delay) {timers.delete(id); timer.callback();}
    }};
}

async function main() {
  {
    const h = harness();
    void h.stream.start(); h.calls[0].respond(); await flush();
    assert(h.stream.isConnected());
    assert.equal(h.calls[0].options.headers["X-Desk-Token"],"first-token");
    void h.stream.start(); assert.equal(h.calls.length,1,"Repeated starts share one connection");
    h.calls[0].reads[0].resolve({value:encoder.encode(": heartbeat\n\n"),done:false}); await flush();
    h.run(100); assert.equal(h.eventCount(),0);
    h.calls[0].reads[1].resolve({value:encoder.encode("event: change\nda"),done:false}); await flush();
    h.run(100); assert.equal(h.eventCount(),0);
    h.calls[0].reads[2].resolve({value:encoder.encode("ta: {}\n\n"),done:false}); await flush();
    h.run(100); assert.equal(h.eventCount(),1,"A split data frame triggers one refresh");
    h.stream.stop();
    h.calls[0].reads[3].reject(new Error("aborted")); await flush();
    assert.equal(h.timers.size,0);
  }
  {
    const h = harness();
    void h.stream.start(); h.calls[0].respond(); await flush();
    h.event("pagehide"); assert(!h.stream.isConnected());
    h.event("pageshow",true); assert.equal(h.calls.length,2,"BFCache restore restarts SSE");
    h.calls[1].respond(); await flush();
    h.calls[0].reads[0].reject(new Error("late abort")); await flush();
    assert(h.stream.isConnected(),"The old reader cannot disconnect its replacement");
    assert.deepEqual(h.statuses,[true,false,true]);
    assert.equal(h.timers.size,0,"The old reader cannot schedule another reconnect");
    h.stream.stop(); h.event("pageshow",true);
    assert.equal(h.calls.length,2,"An explicit stop stays stopped");
    h.calls[1].reads[0].reject(new Error("aborted")); await flush();
  }
  {
    const h = harness();
    void h.stream.start();
    h.stream.stop(); h.setToken("replacement-token"); void h.stream.start();
    h.calls[1].respond(); await flush();
    h.calls[0].respond(401); await flush();
    assert(h.stream.isConnected(),"A stale unauthorized response cannot stop a new token");
    assert.equal(h.calls[1].options.headers["X-Desk-Token"],"replacement-token");
    assert.equal(h.timers.size,0);
    h.stream.stop(); h.calls[1].reads[0].reject(new Error("aborted")); await flush();
  }
  for (const status of [401,403]) {
    const h = harness();
    const started = h.stream.start(); h.calls[0].respond(status); await started;
    assert(!h.stream.isConnected()); assert.equal(h.timers.size,0);
    h.event("pagehide"); h.event("pageshow",true);
    assert.equal(h.calls.length,1,"Authorization failures do not retry on page restore");
  }
  {
    const h = harness();
    void h.stream.start(); h.calls[0].reject(new Error("offline")); await flush();
    assert(!h.stream.isConnected(),"Polling remains the fallback while offline");
    h.run(3000); assert.equal(h.calls.length,2);
    h.calls[1].reject(new Error("offline")); await flush();
    assert([...h.timers.values()].some(timer => timer.delay === 6000));
    h.stream.stop(); h.run(6000); assert.equal(h.calls.length,2);
  }
  console.log("Stream lifecycle smoke passed (frames, BFCache, replacement races, authorization, reconnect).");
}
main().catch(error => {console.error(error); process.exitCode = 1;});
