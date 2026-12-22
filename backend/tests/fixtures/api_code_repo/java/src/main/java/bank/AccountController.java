package bank;

import org.springframework.web.bind.annotation.*;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.client.RestTemplate;

@RestController
@RequestMapping("/v2/accounts")
@PreAuthorize("isAuthenticated()")
public class AccountController {
    private final RestTemplate restTemplate = new RestTemplate();

    @GetMapping
    public List<Account> list(@RequestParam(value = "page", required = false) Integer page) { return null; }

    @GetMapping("/{id}")
    public Account get(@PathVariable Long id) {
        return restTemplate.getForObject("https://kyc.partner-bank.example.co/check/{id}", Account.class, id);
    }

    @PostMapping(value = "/{id}/close", produces = "application/json")
    @PreAuthorize("hasRole('ADMIN')")
    public void close(@PathVariable("id") Long accountId, @RequestBody CloseRequest body) { }

    @RequestMapping(value = {"/debug/dump", "/internal/dump"}, method = RequestMethod.GET)
    public String dump() { return ""; }
}
