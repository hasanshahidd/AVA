package bank.cards;

import javax.ws.rs.*;
import javax.annotation.security.RolesAllowed;

@Path("/cards")
@RolesAllowed("customer")
public class CardResource {
    @GET
    @Path("/{cardId}")
    public Card get(@PathParam("cardId") String cardId, @QueryParam("expand") String expand) { return null; }

    @POST
    @Path("/{cardId}/block")
    @RolesAllowed("teller")
    public void block(@PathParam("cardId") String cardId) {
        HttpsURLConnection c = (HttpsURLConnection) new URL("http://legacy-switch.example-switch.com/block").openConnection();
        c.setHostnameVerifier((h, s) -> true);
    }
}
