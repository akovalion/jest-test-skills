'use strict'

// Additional reporter for one targeted Jest 27.5.1 suite. Keep --json unmodified.
const fs = require('node:fs')

function destination (file) {
  const files = process.argv.filter(x => x.startsWith('--outputFile='))
  if (files.length !== 1 || !/\/(before|during|after|unit|integration)\.json$/.test(files[0])) {
    throw new Error('Expected one mutation output')
  }
  const path = files[0].slice('--outputFile='.length)
  if (/\/(unit|integration)\.json$/.test(path)) {
    return path + '.' + require('node:crypto').createHash('sha256').update(file).digest('hex') + '.circus.json'
  }
  return path + '.circus'
}

module.exports = class CircusReporter {
  onTestResult (test, result) {
    if (!/\/jest-circus\/runner\.js$/.test(test.context.config.testRunner)) {
      throw new Error('Expected jest-circus')
    }
    const rows = result.testResults.map(row => ({
      fullName: row.fullName, status: row.status, location: row.location,
      invocations: row.invocations, retryReasons: row.retryReasons,
      failing: row.failing,
      failureDetails: row.failureDetails.map(detail => {
        const match = detail && detail.matcherResult
        return match ? { matcherResult: { name: match.name, pass: match.pass } } : {}
      })
    }))
    fs.writeFileSync(destination(result.testFilePath), JSON.stringify({
      path: result.testFilePath, rows
    }), { flag: 'wx', mode: 0o600 })
  }
}
