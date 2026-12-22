package bank;
@RestController
public class FakeTestController {
    @GetMapping("/only-in-tests")
    public String x() { return ""; }
}
