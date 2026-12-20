'use strict'

// Jest 27 reports a constant numPassingAsserts of zero. Observe the actual
// counter before circus clears it. Never add, replace or suppress an assertion.
const fs = require('node:fs')
const files = process.argv.filter(x => x.startsWith('--outputFile='))
if (files.length !== 1 || !/\/(before|during|after|unit|integration)\.json$/.test(files[0]) ||
    typeof test.failing !== 'undefined') throw new Error('Unsupported Jest run')
const path = files[0].slice('--outputFile='.length)
const out = /\/(unit|integration)\.json$/.test(path)
  ? path + '.' + require('node:crypto').createHash('sha256').update(expect.getState().testPath).digest('hex') + '.assertions.json'
  : path + '.assertions'
const observed = []
afterEach(() => {
  const state = expect.getState()
  observed.push({ fullName: state.currentTestName, count: state.assertionCalls })
})
afterAll(() => {
  fs.writeFileSync(out, JSON.stringify(observed), { flag: 'wx', mode: 0o600 })
})
