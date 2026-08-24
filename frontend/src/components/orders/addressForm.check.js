// Runnable check for address-form seeding:
//   node src/components/orders/addressForm.check.js
import assert from "node:assert/strict";
import { seedFrom, BLANK_FORM } from "./addressForm.js";

// What GET /dropdowns/customers/{type}/{id}/addresses actually returns.
const fromPicker = {
  address_id: 42,
  name: "Ramesh Kumar",
  mobile: "9876543210",
  address_line: "12 MG Road",
  locality: "Indiranagar",
  city: "Bengaluru",
  state_id: 16,
  state_name: "Karnataka",
  pincode: "560038",
  landmark: "Near the metro",
  alternate_phone: "",
  address_type: "WORK",
  email: "",
  gst: "",
  label: "12 MG Road, Bengaluru - 560038",
};

const seeded = seedFrom(fromPicker);

// Every editable column survives the round trip. A field dropped here saves back
// as blank onto a real delivery address.
assert.equal(seeded.name, "Ramesh Kumar");
assert.equal(seeded.mobile, "9876543210");
assert.equal(seeded.address_line, "12 MG Road");
assert.equal(seeded.locality, "Indiranagar");
assert.equal(seeded.city, "Bengaluru");
assert.equal(seeded.pincode, "560038");
assert.equal(seeded.landmark, "Near the metro");
assert.equal(seeded.address_type, "WORK");

// state_id must be a STRING or the <select> shows "Select state" and the staffer
// re-picks a state they never changed.
assert.equal(seeded.state_id, "16");

// Nothing that is not a form column may ride along into the PUT body.
assert.deepEqual(Object.keys(seeded).sort(), Object.keys(BLANK_FORM).sort());
assert.ok(!("label" in seeded) && !("state_name" in seeded));
assert.ok(!("address_id" in seeded));

// Blank optionals stay blank rather than becoming the string "undefined".
assert.equal(seeded.email, "");
assert.equal(seeded.gst, "");
assert.equal(seeded.alternate_phone, "");

// Creating a new address starts empty, with the type defaulted.
const blank = seedFrom(null);
assert.equal(blank.name, "");
assert.equal(blank.state_id, "");
assert.equal(blank.address_type, "HOME");

// An address with no state on file must not seed the literal "null".
assert.equal(seedFrom({ name: "X", state_id: null }).state_id, "");

// Seeding must never hand back the shared constant — editing the form would
// otherwise mutate the blank template for every later address.
assert.notEqual(seedFrom(null), BLANK_FORM);
seedFrom(null).name = "mutated";
assert.equal(BLANK_FORM.name, "");

console.log("addressForm: all ok");
