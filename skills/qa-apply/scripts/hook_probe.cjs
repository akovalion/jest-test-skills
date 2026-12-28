'use strict'
// A local, opt-in Node preload. Record the bytes compiled for the one approved main script.
const fs = require('fs')
const path = require('path')
const Module = require('module')
const { createHash } = require('crypto')
const source = process.env.JEST_QA_HOOK
const output = process.env.JEST_QA_TRACE
if (!source || !output || !path.isAbsolute(source) || path.resolve(process.argv[1]) !== source ||
    fs.realpathSync(source) !== source || process.cwd() !== path.dirname(source) ||
    path.resolve(source, '../../../..') !== path.dirname(output) ||
    !/^(before|during|after)\.hook\.json$/.test(path.basename(output))) {
  throw new Error('Invalid isolated hook invocation')
}
const base = path.resolve(source, '../../..')
const digest = value => createHash('sha256').update(value).digest('hex')
// The outer process owns the trace. An exit listener inside the hook can change
// process.exitCode after another listener has already observed a zero exit.
if (process.env.JEST_QA_CHILD !== 'isolated') {
  const child = require('child_process').spawnSync(process.execPath, ['--require', __filename, source], {
    cwd: process.cwd(), env: {...process.env, JEST_QA_CHILD: 'isolated'},
    stdio: ['inherit', 'inherit', 'inherit', 'pipe'], encoding: 'utf8'
  })
  if (child.error || child.signal || child.status !== 0 || !child.output[3]) {
    throw new Error('Isolated hook did not finish normally')
  }
  const proof = JSON.parse(child.output[3])
  fs.writeFileSync(output, JSON.stringify({...proof, code: child.status}), {flag: 'wx', mode: 0o600})
  process.exit(0)
}
delete process.env.JEST_QA_CHILD
const initial = []
function snapshot(dir) {
  for (const name of fs.readdirSync(dir).sort()) {
    const file = path.join(dir, name)
    const stat = fs.lstatSync(file)
    const rel = path.relative(base, file)
    if (stat.isDirectory()) {
      initial.push([rel, 'dir'])
      snapshot(file)
    } else if (stat.isFile() && stat.nlink === 1) {
      if (file !== source) initial.push([rel, digest(fs.readFileSync(file))])
    } else {
      throw new Error('Unsupported hook fixture')
    }
  }
}
snapshot(base)
const fixtures = digest(JSON.stringify(initial))
const compile = Module.prototype._compile
Module.prototype._compile = function (content, file, ...args) {
  if (file === source && this.id === '.') {
    Module.prototype._compile = compile
    const sha = digest(content)
    const value = compile.call(this, content, file, ...args)
    fs.writeSync(3, JSON.stringify({source, sha, fixtures}))
    return value
  }
  return compile.call(this, content, file, ...args)
}
