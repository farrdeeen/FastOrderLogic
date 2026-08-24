// src/components/orders/addressForm.js
// Seeding for the order lightbox's address form, kept out of the component so it
// can be checked on its own — this decides what gets written back onto a real
// delivery address, and a field it drops silently saves as blank.

export const BLANK_FORM = {
  name: "",
  mobile: "",
  pincode: "",
  locality: "",
  address_line: "",
  city: "",
  state_id: "",
  landmark: "",
  alternate_phone: "",
  address_type: "HOME",
  email: "",
  gst: "",
};

// Whitelisted against BLANK_FORM's own keys: the picker payload also carries
// address_id, label and state_name, and none of those are columns the form may
// post back.
export function seedFrom(address) {
  if (!address) return { ...BLANK_FORM };
  const seeded = { ...BLANK_FORM };
  for (const key of Object.keys(BLANK_FORM)) {
    if (address[key] != null && address[key] !== "") seeded[key] = address[key];
  }
  // The <select> matches its options by string. A numeric state_id would leave
  // it showing "Select state", and the staffer would have to re-pick a state
  // they never meant to change — or save the address without one.
  seeded.state_id = address.state_id != null ? String(address.state_id) : "";
  return seeded;
}
