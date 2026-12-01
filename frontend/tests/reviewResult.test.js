import assert from "node:assert/strict";
import test from "node:test";
import {reviewResult} from "../src/reviewResult.js";

const completed = {
  status: "completed", coverage_verified: true, changed_files: 1, inspected_count: 1,
  finding_count: 0, files: [{path: "app.py", inspected: true, diff_fetched: true, investigation: "reviewed", findings: []}],
};
test("legacy and missing results cannot be presented as a clean review", () => {
  assert.throws(() => reviewResult({status:"completed",manifest:["app.py"],inspected:[0],findings:[{}]}));
  assert.throws(() => reviewResult({...completed, files:[{path:"app.py"}]}));
  for (const fields of [{files:[]},{files:[{...completed.files[0], investigation:"investigating"}]},
    {files:[{...completed.files[0], diff_fetched:false}]},{inspected_count:0},{coverage_verified:false},
    {coverage_verified:undefined},{finding_count:1},{files:[{path:"app.py",inspected:false,findings:[]}]}]) {
    assert.equal(reviewResult({...completed,...fields}).status,"incomplete");
  }
});
test("verified reports preserve findings and legitimate clean verdicts", () => {
  assert.equal(reviewResult(completed),completed);
  const withFinding = {...completed, finding_count:1,files:[{...completed.files[0], findings:[{issue:"problem"}]}]};
  assert.equal(reviewResult(withFinding),withFinding);
});
