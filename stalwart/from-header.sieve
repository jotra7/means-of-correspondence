require ["variables", "envelope", "reject"];

if not string :is "${env.authenticated_as}" "" {
    if not address :all :comparator "i;unicode-casemap" :is "from" "${envelope.from}" {
        reject "550 5.7.1 The From header must match the sender address.";
    }
}
